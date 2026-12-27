# logit_lens.py - מה היה הניבוי של המודל אחרי כל שכבה? (טכניקת logit lens)
# התקנה:  pip install torch transformers
# הרצה:   python logit_lens.py
import datetime, json
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

MODEL = "gpt2"                       # מודל פתוח קטן (12 שכבות). אפשר להחליף למודל פתוח אחר
PROMPT = "The capital of France is"  # הטקסט שאחריו מנבאים את הטוקן הבא
TOP = 5


def final_norm(model):
    # שכבת הנרמול האחרונה, לפני ההמרה להסתברויות
    if hasattr(model, "transformer") and hasattr(model.transformer, "ln_f"):
        return model.transformer.ln_f          # GPT-2
    if hasattr(model, "model") and hasattr(model.model, "norm"):
        return model.model.norm                # Llama, Qwen, Mistral
    raise RuntimeError("לא נמצאה שכבת נרמול סופית במודל הזה")


@torch.no_grad()
def lens(model, tok, input_ids):
    if True:
        out = model(input_ids, output_hidden_states=True)
    hs = out.hidden_states                     # [אחרי embedding, אחרי שכבה 1, ..., אחרי שכבה N]
    norm, head = final_norm(model), model.get_output_embeddings()
    rows = []
    for i, h in enumerate(hs):
        v = h[0, -1]                           # הוקטור של הטוקן האחרון
        if i < len(hs) - 1:                    # הווקטור האחרון כבר עבר נרמול בתוך המודל
            v = norm(v)
        probs = torch.softmax(head(v), dim=-1)
        p, idx = probs.topk(TOP)
        rows.append({"layer": i,
                     "top": [(tok.decode([int(t)]), round(float(x), 4)) for t, x in zip(idx, p)]})
    return rows


if __name__ == "__main__":
    tok = AutoTokenizer.from_pretrained(MODEL)
    model = AutoModelForCausalLM.from_pretrained(MODEL).eval()
    ids = tok(PROMPT, return_tensors="pt").input_ids
    rows = lens(model, tok, ids)
    print("model:", MODEL, "| date:", datetime.date.today(), "| prompt:", repr(PROMPT))
    print("layers:", len(rows) - 1, "| tokens:", [tok.decode([int(t)]) for t in ids[0]])
    for r in rows:
        name = "embedding" if r["layer"] == 0 else f"layer {r['layer']}"
        print(f"{name:>10}: " + " | ".join(f"{t!r} {p:.3f}" for t, p in r["top"]))
    with open("logit_lens_result.json", "w", encoding="utf-8") as f:
        json.dump({"model": MODEL, "date": str(datetime.date.today()), "prompt": PROMPT, "rows": rows},
                  f, ensure_ascii=False, indent=1)
    print("נשמר ב- logit_lens_result.json")
