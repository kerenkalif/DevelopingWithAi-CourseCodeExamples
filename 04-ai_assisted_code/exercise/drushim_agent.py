"""
גרסת "סוכן" (Agent) לאיסוף משרות מ-drushim.co.il - עם LangChain.

מה ההבדל מ-drushim_python_jobs.py?
------------------------------------------------------------------
drushim_python_jobs.py = קוד מתוסרט: *אני* כתבתי מראש את כל הצעדים
    (גלילה, מיון לפי זמן, חילוץ) וה-LLM רק מחלץ שדות מטקסט.

drushim_agent.py (הקובץ הזה) = סוכן: נותנים ל-Claude "כלים" שמפעילים
    את הדפדפן, ומשימה בשפה חופשית. *Claude* מחליט בעצמו מה לעשות בכל
    צעד - בדיוק כמו כשמריצים פרומפט ב-Claude AI עם דפדפן.

הקסם כאן: אין פונקציית מיון לפי זמן ואין לוגיקת חילוץ - Claude קורא
את הכרטיסים, מבין לבד מי החדש ביותר, ומחליט אילו שדות לשמור.

הסוכן בנוי על אותה תבנית כמו 07-..._langchain_with_create_agent.py:
מסמנים פונקציות עם @tool, ו-create_agent מריץ את לולאת הכלים בשבילנו.

הרצה ראשונה:
    pip install playwright langchain langchain-anthropic
    playwright install chromium
    $env:ANTHROPIC_API_KEY="..."      (PowerShell)
    python drushim_agent.py
"""

import csv
import json
import os
import sys
import time

from langchain_core.tools import tool
from langchain.agents import create_agent
from playwright.sync_api import sync_playwright

MODEL = "claude-sonnet-4-6"  # איזון טוב לסוכן. opus-4-8 = חכם יותר, haiku-4-5 = זול יותר

# הדפדפן והכרטיסים שנאספו - משותפים לכל הכלים לאורך ריצת הסוכן
_page = None
_cards = []


# ---------------------------------------------------------------------------
# הכלים (tools) שעומדים לרשות Claude. הדקורטור @tool הופך כל פונקציה לכלי,
# וה-docstring + רמזי הטיפוסים הם מה ש-Claude קורא כדי להבין מתי ואיך לקרוא לו.
# ---------------------------------------------------------------------------
@tool
def search_jobs(query: str) -> str:
    """מחפש משרות באתר drushim.co.il לפי מילת חיפוש, גולל כדי לטעון את כל
    התוצאות (האתר משתמש בגלילה אינסופית), ומחזיר כמה משרות נמצאו.

    Args:
        query: מילת החיפוש, למשל 'python developer'.
    """
    url = f"https://www.drushim.co.il/jobs/search/{query.replace(' ', '%20')}/"
    _page.goto(url, wait_until="networkidle", timeout=60_000)
    _page.wait_for_selector(".job-item", timeout=30_000)

    previous, stable = -1, 0
    while stable < 3:
        _page.mouse.wheel(0, 20_000)
        time.sleep(1.5)
        count = _page.locator(".job-item").count()
        stable = stable + 1 if count == previous else 0
        previous = count

    global _cards
    _cards = _page.eval_on_selector_all(
        ".job-item",
        """els => els.map(el => {
            const a = el.querySelector('a[href*="/job/"]');
            return { url: a ? a.href : null, text: el.innerText };
        }).filter(c => c.url)""",
    )
    return f"נמצאו {len(_cards)} משרות עבור '{query}'."


@tool
def list_jobs() -> str:
    """מחזיר את כל המשרות שנמצאו בחיפוש כ-JSON. לכל משרה יש 'url' ו-'text'
    (טקסט הכרטיס - מכיל את שם התפקיד, החברה, המיקום, ולפני כמה זמן פורסמה).
    השתמש בזה כדי לבחור את המשרות החדשות ביותר לפי זמן הפרסום שבטקסט.
    """
    brief = [{"url": c["url"], "text": " ".join(c["text"].split())[:200]} for c in _cards]
    return json.dumps(brief, ensure_ascii=False)


@tool
def read_job(url: str) -> str:
    """פותח עמוד משרה ספציפי ומחזיר את הטקסט המלא שלו (תיאור התפקיד והדרישות).

    Args:
        url: הקישור המלא לעמוד המשרה.
    """
    _page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    _page.wait_for_timeout(1_500)
    text = " ".join(_page.evaluate("() => document.body.innerText").split())
    return text[:5_000]


@tool
def save_to_csv(filename: str, rows_json: str) -> str:
    """שומר את המשרות שנאספו לקובץ CSV (בקידוד שנפתח נכון באקסל עם עברית).

    Args:
        filename: שם הקובץ, למשל 'jobs.csv'.
        rows_json: מערך JSON של אובייקטים; כל אובייקט הוא משרה אחת,
            והמפתחות שלו הם שמות העמודות.
    """
    rows = json.loads(rows_json)
    if not rows:
        return "לא התקבלו שורות לשמירה."
    with open(filename, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    return f"נשמרו {len(rows)} משרות לקובץ {filename}."


SYSTEM = (
    "אתה סוכן שמפעיל דפדפן כדי לאסוף משרות מאתר drushim.co.il. "
    "השתמש בכלים שניתנו לך כדי לבצע את המשימה צעד אחר צעד. "
    "כדי לבחור את המשרות החדשות ביותר, הסתכל על זמן הפרסום שמופיע "
    "בטקסט של כל כרטיס (למשל 'לפני 5 דקות' חדש יותר מ'לפני 3 ימים')."
)


# ---------------------------------------------------------------------------
# הרצת הסוכן: create_agent מקבל את המודל, הכלים והפרומפט - ומריץ בעצמו את
# לולאת הכלים. הפונקציה מקבלת תיאור תפקיד ושם קובץ יעד ובונה מהם את המשימה.
# ---------------------------------------------------------------------------
def collect_jobs(job_description: str, output_path: str, max_jobs: int = 10) -> None:
    """אוסף משרות מ-drushim.co.il לפי תיאור תפקיד ושומר אותן לקובץ CSV.

    Args:
        job_description: תיאור התפקיד לחיפוש, למשל 'python developer'.
        output_path: שם הקובץ אליו יישמרו התוצאות, למשל 'drushim_agent_jobs.csv'.
        max_jobs: כמה משרות חדשות לאסוף (ברירת מחדל 10).
    """
    task = (
        f"היכנס לאתר drushim, חפש '{job_description}', וקח את {max_jobs} המשרות החדשות ביותר. "
        "עבור כל משרה שמור: תפקיד, חברה, מיקום, תיאור ודרישות, ותאריך פרסום. "
        f"שמור את התוצאות לקובץ בשם {output_path}."
    )

    agent = create_agent(
        model=MODEL,
        tools=[search_jobs, list_jobs, read_job, save_to_csv],
        system_prompt=SYSTEM,
    )

    global _page
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        _page = browser.new_page()

        result = agent.invoke({"messages": [{"role": "user", "content": task}]})

        # מדפיסים את כל ההודעות שהסוכן ייצר לאורך הדרך
        for message in result["messages"]:
            message.pretty_print()

        browser.close()


def main() -> None:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("חסר משתנה סביבה ANTHROPIC_API_KEY")
    collect_jobs("python developer", "drushim_agent_jobs.csv")


if __name__ == "__main__":
    main()
