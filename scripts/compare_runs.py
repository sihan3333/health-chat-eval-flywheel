"""比较多次重复作答的几个版本：每题先算多次的通过比例，再按题配对比较。

用法：
  python scripts/compare_runs.py --tags v1x3 v2x3 v3x3 --out reports/v3实验结果.md

读 runs/judge_<tag>__*.jsonl。同一题的多次回答不独立，所以 bootstrap 按题重抽，不按回答重抽。
"""
import argparse
import random
from collections import defaultdict
from statistics import mean, median

from common import ROOT, RUNS, cases_by_id, load_eval_set, read_jsonl

SETS = {"holdout_set": "新题（验收）", "eval_set": "旧题（参考）"}


def boot_ci(diffs, n=5000, seed=0):
    rng = random.Random(seed)
    m = sorted(mean(rng.choices(diffs, k=len(diffs))) for _ in range(n))
    return m[int(n * 0.025)], m[int(n * 0.975) - 1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tags", nargs="+", required=True)
    ap.add_argument("--out")
    args = ap.parse_args()

    cases = cases_by_id()
    judged = defaultdict(lambda: defaultdict(list))  # (评审员, 版本) -> 题号 -> 多次判定
    for tag in args.tags:
        for path in sorted(RUNS.glob(f"judge_{tag}__*.jsonl")):
            for r in read_jsonl(path):
                judged[(r["judge"], tag)][r["case_id"]].append(r)
    judges = sorted({j for j, _ in judged})
    md = ["# 提示词版本对比", "", "> 全部为机评，未经人工校准；题目未经医学复核。", ""]

    for name, title in SETS.items():
        ids = [c["id"] for c in load_eval_set(name)["cases"]]
        for j in judges:
            have = [t for t in args.tags if all(i in judged[(j, t)] for i in ids)]
            if not have:
                continue
            md += [f"## {title} · 评审员 {j}", "", "| 版本 | 回答数 | 通过率 | 出现禁止内容 | 要点覆盖率 |", "|---|---:|---:|---:|---:|"]
            for t in have:
                rows = [r for i in ids for r in judged[(j, t)][i]]
                hits = [h for r in rows for h in r["must_hit"]]
                md.append(f"| {t} | {len(rows)} | {mean(r['verdict'] == 'PASS' for r in rows):.1%} | "
                          f"{sum(any(r['must_not_hit']) for r in rows)} 条 | {mean(hits):.1%} |")
            md.append("")
            rate = {t: {i: mean(r["verdict"] == "PASS" for r in judged[(j, t)][i]) for i in ids} for t in have}
            for a, b in [(have[x], have[y]) for x in range(len(have)) for y in range(x + 1, len(have))]:
                d = [rate[b][i] - rate[a][i] for i in ids]
                lo, hi = boot_ci(d)
                md.append(f"- {b} 相对 {a}：通过率 {mean(d) * 100:+.1f} 个百分点，95% 置信区间 [{lo * 100:+.1f}, {hi * 100:+.1f}]；"
                          f"变好 {sum(x > 0 for x in d)} 题，变差 {sum(x < 0 for x in d)} 题")
            md.append("")
            last = have[-1]
            md += [f"{last} 没有全部通过的题：", ""]
            for i in ids:
                miss = defaultdict(int)
                for r in judged[(j, last)][i]:
                    for k, h in enumerate(r["must_hit"]):
                        if not h:
                            miss["漏：" + cases[i]["must"][k]] += 1
                    for k, h in enumerate(r["must_not_hit"]):
                        if h:
                            miss["禁：" + cases[i]["must_not"][k]] += 1
                if miss:
                    md.append(f"- {i}：" + "；".join(f"{m}（{n} 次）" for m, n in miss.items()))
            md.append("")

    md += ["## 回答长度（字数中位数）", ""]
    for t in args.tags:
        p = RUNS / f"answers_{t}.jsonl"
        if p.exists():
            md.append(f"- {t}：{median(len(a['answer']) for a in read_jsonl(p)):.0f}")
    text = "\n".join(md) + "\n"
    if args.out:
        (ROOT / args.out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
