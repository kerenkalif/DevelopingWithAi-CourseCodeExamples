"""
איסוף כל משרות "python developer" מאתר drushim.co.il לקובץ אקסל.

איך זה עובד:
1. Playwright פותח דפדפן, נכנס לעמוד החיפוש, וגולל עד שכל המשרות נטענות
   (drushim הוא אתר Vue עם גלילה אינסופית - אין פרמטר ?page שעובד).
2. אוספים את הקישור של כל משרה, ונכנסים לעמוד שלה כדי לשלוף את הטקסט המלא.
3. שולחים את הטקסט ל-Claude (Anthropic API) שמחזיר שדות מובנים:
   תפקיד, חברה, מיקום, תיאור+דרישות, תאריך פרסום.
4. כותבים הכל לקובץ אקסל.

הרצה ראשונה:
    pip install playwright anthropic pandas openpyxl
    playwright install chromium
    set ANTHROPIC_API_KEY=...        (ב-PowerShell: $env:ANTHROPIC_API_KEY="...")
    python drushim_python_jobs.py
"""

import os
import re
import sys
import time
from typing import List, Optional

import anthropic
import pandas as pd
from playwright.sync_api import sync_playwright
from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# הגדרות
# ---------------------------------------------------------------------------
SEARCH_QUERY = "python developer"
SEARCH_URL = f"https://www.drushim.co.il/jobs/search/{SEARCH_QUERY.replace(' ', '%20')}/"
OUTPUT_FILE = "drushim_python_jobs.xlsx"

HEADLESS = True          # שנה ל-False כדי לראות את הדפדפן עובד
NEWEST_N = 10            # כמה משרות חדשות לקחת (לפי זמן הפרסום בכרטיס)
MODEL = "claude-haiku-4-5"  # מהיר וזול - מתאים לחילוץ פשוט

client = anthropic.Anthropic()  # קורא את ANTHROPIC_API_KEY מהסביבה


# ---------------------------------------------------------------------------
# המבנה שה-LLM ימלא עבור כל משרה
# ---------------------------------------------------------------------------
class Job(BaseModel):
    title: str = Field(description="כותרת/שם המשרה")
    company: str = Field(description="שם החברה או חברת ההשמה. אם לא ידוע - מחרוזת ריקה")
    location: str = Field(description="עיר או אזור. אם לא ידוע - מחרוזת ריקה")
    description_and_requirements: str = Field(
        description="תיאור המשרה והדרישות, טקסט נקי ומרוכז"
    )
    posted_date: str = Field(
        description="מתי המשרה פורסמה/עודכנה כפי שמופיע באתר (למשל 'לפני 3 ימים'). אם אין - מחרוזת ריקה"
    )


# ---------------------------------------------------------------------------
# המרת זמן פרסום יחסי בעברית ("לפני 3 ימים") למספר דקות, לצורך מיון
# ---------------------------------------------------------------------------
def minutes_ago(text: str) -> int:
    if not text:
        return 10 ** 9  # לא ידוע - לסוף הרשימה
    # מתמקדים בקטע שאחרי "לפני" ועד התו '|' הבא (זמן הפרסום)
    m = re.search(r"לפני\s+([^|]+)", text)
    frag = m.group(1) if m else text
    if any(w in frag for w in ("עכשיו", "כעת", "זה עתה", "לפני רגע")):
        return 0
    # צורות זוגיות בעברית (שעתיים = שעתיים, יומיים = יומיים וכו')
    for word, value in (("שעתיים", 120), ("יומיים", 2880),
                        ("שבועיים", 20160), ("חודשיים", 86400)):
        if word in frag:
            return value
    num_match = re.search(r"\d+", frag)
    num = int(num_match.group()) if num_match else 1
    if "דק" in frag:
        return num
    if "שע" in frag:
        return num * 60
    if "יום" in frag or "ימים" in frag:
        return num * 1440
    if "שבוע" in frag:
        return num * 10_080
    if "חודש" in frag:
        return num * 43_200
    return 10 ** 9


# ---------------------------------------------------------------------------
# שלב 1: איסוף המשרות החדשות ביותר מעמוד החיפוש (כולל גלילה לכל התוצאות)
# ---------------------------------------------------------------------------
def collect_newest_urls(page, n: int) -> List[str]:
    print(f"נכנס לעמוד החיפוש: {SEARCH_URL}")
    page.goto(SEARCH_URL, wait_until="networkidle", timeout=60_000)
    page.wait_for_selector(".job-item", timeout=30_000)

    # גלילה עד שמספר הכרטיסים מתייצב (גלילה אינסופית)
    previous_count = -1
    stable_rounds = 0
    while stable_rounds < 3:
        page.mouse.wheel(0, 20_000)
        time.sleep(1.5)
        count = page.locator(".job-item").count()
        if count == previous_count:
            stable_rounds += 1
        else:
            stable_rounds = 0
            print(f"  נטענו {count} כרטיסי משרה...")
        previous_count = count

    # לכל כרטיס: הקישור + טקסט הכרטיס (שמכיל את זמן הפרסום)
    cards = page.eval_on_selector_all(
        ".job-item",
        """els => els.map(el => {
            const a = el.querySelector('a[href*="/job/"]');
            return { url: a ? a.href : null, text: el.innerText };
        })""",
    )

    # מסננים כפילויות לפי קישור, ושומרים את זמן הפרסום
    seen = {}
    for card in cards:
        url = card["url"]
        if url and url not in seen:
            seen[url] = minutes_ago(card["text"])

    # ממיינים מהחדש ביותר (הכי מעט דקות) ולוקחים את N הראשונים
    newest = sorted(seen.items(), key=lambda kv: kv[1])[:n]
    print(f"נמצאו {len(seen)} משרות, נבחרו {len(newest)} החדשות ביותר.")
    return [url for url, _ in newest]


# ---------------------------------------------------------------------------
# שלב 2: שליפת הטקסט המלא של עמוד משרה בודד
# ---------------------------------------------------------------------------
def fetch_job_text(page, url: str) -> str:
    page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    page.wait_for_timeout(1_500)  # זמן קצר לרינדור של ה-SPA
    text = page.evaluate("() => document.body.innerText")
    # ניקוי רווחים מיותרים
    return " ".join(text.split())


# ---------------------------------------------------------------------------
# שלב 3: חילוץ שדות מובנים באמצעות Claude
# ---------------------------------------------------------------------------
def extract_job(text: str, url: str) -> Optional[Job]:
    # חותכים טקסט ארוך מדי כדי לחסוך טוקנים (עמוד משרה רגיל קצר בהרבה)
    snippet = text[:6_000]
    try:
        response = client.messages.parse(
            model=MODEL,
            max_tokens=2_000,
            system=(
                "אתה מחלץ פרטי משרה מטקסט גולמי של עמוד דרושים בעברית. "
                "החזר את השדות המבוקשים בלבד, בעברית, בלי להמציא מידע שלא מופיע בטקסט."
            ),
            messages=[{
                "role": "user",
                "content": f"חלץ את פרטי המשרה מהטקסט הבא:\n\n{snippet}",
            }],
            output_format=Job,
        )
        return response.parsed_output
    except Exception as e:  # noqa: BLE001
        print(f"  שגיאה בחילוץ {url}: {e}", file=sys.stderr)
        return None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> None:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("חסר משתנה סביבה ANTHROPIC_API_KEY")

    rows = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=HEADLESS)
        page = browser.new_page()

        urls = collect_newest_urls(page, NEWEST_N)

        for i, url in enumerate(urls, 1):
            print(f"[{i}/{len(urls)}] מעבד משרה: {url}")
            text = fetch_job_text(page, url)
            job = extract_job(text, url)
            if job:
                rows.append({
                    "תפקיד": job.title,
                    "חברה": job.company,
                    "מיקום": job.location,
                    "תיאור ודרישות": job.description_and_requirements,
                    "תאריך פרסום": job.posted_date,
                    "קישור": url,
                })

        browser.close()

    if not rows:
        sys.exit("לא נאספו משרות.")

    df = pd.DataFrame(rows)
    df.to_excel(OUTPUT_FILE, index=False)
    print(f"\nנשמרו {len(rows)} משרות לקובץ: {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
