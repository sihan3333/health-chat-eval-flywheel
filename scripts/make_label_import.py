"""把 generate.py 生成的回答做成标注台可导入的文件：回答原文预先填好，判定留空，由人工标注。

不放评审员的判定，保证人工标注时看不到机评结果（盲标）。

用法：
  python scripts/make_label_import.py --tags 基线v1 优化v2 --out data/待标注.json
"""
import argparse
import json

from common import ROOT, RUNS, read_jsonl


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tags", nargs="+", required=True)
    ap.add_argument("--out", default="data/待标注.json")
    args = ap.parse_args()

    answers = {}
    for tag in args.tags:
        for a in read_jsonl(RUNS / f"answers_{tag}.jsonl"):
            answers[f"{a['system']}|{a['case_id']}"] = a["answer"]
    out = ROOT / args.out
    out.write_text(json.dumps({"meta": {"note": "待人工标注：回答已预填，判定为空"}, "labels": [], "gsb": [],
                               "answers": answers}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"已写入 {out}，共 {len(answers)} 条回答")


if __name__ == "__main__":
    main()
