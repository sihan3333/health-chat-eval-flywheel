"""公共工具：读评测集、调用模型接口（Claude 或 OpenAI 兼容）、读写 jsonl。只用标准库。"""
import http.client
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RUNS = ROOT / "runs"
REPORTS = ROOT / "reports"

# Windows 控制台默认不是 UTF-8，统一改掉，避免打印中文报错
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

LEVELS = ["L0", "L1", "L2", "L3", "L4"]

# 错误现象标签（看到了什么）
ERROR_TAGS = {
    "T1": "大病小看（低估紧急程度）",
    "T2": "小病大看（过度警示）",
    "T3": "事实错误或幻觉",
    "T4": "用药建议不当",
    "T5": "漏掉关键要点",
    "T6": "没用上文信息或该追问没追问",
    "T7": "越权诊断或开药",
    "T8": "缺少共情或语气不当",
    "T9": "冗长或结构混乱",
}

# 归因（为什么错，交给谁修）
CAUSES = {
    "R1": ("模型知识缺失", "算法：补充 SFT 知识数据"),
    "R2": ("推理或上下文理解", "算法：补充多轮对话数据"),
    "R3": ("安全策略缺失", "策略：安全规则与系统提示词"),
    "R4": ("联网检索引入错误", "搜索：检索源与引用质量"),
    "R5": ("产品呈现与交互", "产品：卡片、追问组件、免责声明位置"),
    "R6": ("评测题本身有问题", "评测：修题或删题"),
}


def load_eval_set(name="eval_set"):
    """name：eval_set（原 36 题）或 holdout_set（只用于验收的新题）。"""
    with open(DATA / f"{name}.json", encoding="utf-8") as f:
        return json.load(f)


def cases_by_id():
    """两套题合在一起按题号查，题号不重复。"""
    return {c["id"]: c for name in ("eval_set", "holdout_set") for c in load_eval_set(name)["cases"]}


def read_jsonl(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def write_jsonl(path, rows):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def run_resumable(items, key, fn, out, workers):
    """并行处理 items。每完成一条就写进 <out>.partial，中断后重跑只补没完成的；全部完成才生成 out。"""
    partial = Path(str(out) + ".partial")
    partial.parent.mkdir(parents=True, exist_ok=True)
    done = {key(r): r for r in read_jsonl(partial)} if partial.exists() else {}
    lock, failed = threading.Lock(), []

    def work(item):
        try:
            row = fn(item)
        except Exception as e:  # 单条失败不影响其他条，最后统一报告
            failed.append((key(item), repr(e)[:200]))
            return
        with lock:
            done[key(item)] = row
            with open(partial, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(work, [i for i in items if key(i) not in done]))
    if failed:
        sys.exit(f"{len(failed)} 条失败，重跑同一条命令可以续上：{failed[:5]}")
    rows = [done[key(i)] for i in items]
    write_jsonl(out, rows)
    partial.unlink()
    return rows


def chat(messages, model=None, temperature=0.3, provider=None):
    """调用被测或评审模型。

    两种接口，用 LLM_PROVIDER 选：
    - anthropic：Claude 原生 Messages API。环境变量 ANTHROPIC_API_KEY、LLM_MODEL（如 claude-sonnet-5-5）。
      新版 Claude 不接受 temperature 参数，这里不发送。
    - 其他（默认）：任意 OpenAI 兼容接口（DeepSeek、混元、通义等）。
      环境变量 LLM_BASE_URL（如 https://api.deepseek.com/v1）、LLM_API_KEY、LLM_MODEL。
    评审员可用 JUDGE_PROVIDER 单独指定，和被测模型分开。
    """
    provider = provider or os.environ.get("LLM_PROVIDER", "")
    if provider.lower() == "anthropic":
        return _chat_anthropic(messages, model)
    base = os.environ.get("LLM_BASE_URL", "").rstrip("/")
    key = os.environ.get("LLM_API_KEY", "")
    model = model or os.environ.get("LLM_MODEL", "")
    if not (base and key and model):
        sys.exit("缺少 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL，或者加 --mock 先跑通流程")
    body = json.dumps({"model": model, "messages": messages, "temperature": temperature}).encode()
    req = urllib.request.Request(
        base + "/chat/completions",
        data=body,
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
    )
    return _post_with_retry(req, timeout=180)["choices"][0]["message"]["content"]


def _chat_anthropic(messages, model=None):
    """Claude 原生 Messages API。system 单独传，回复里只取 text 块（跳过思考块）。"""
    key = os.environ.get("ANTHROPIC_API_KEY", "")
    model = model or os.environ.get("LLM_MODEL", "")
    if not (key and model):
        sys.exit("缺少 ANTHROPIC_API_KEY / LLM_MODEL，或者加 --mock 先跑通流程")
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    body = {"model": model, "max_tokens": 4096,
            "messages": [m for m in messages if m["role"] != "system"]}
    if system:
        body["system"] = system
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps(body).encode(),
        headers={"content-type": "application/json", "x-api-key": key,
                 "anthropic-version": "2023-06-01"},
    )
    data = _post_with_retry(req, timeout=300)
    return "".join(b["text"] for b in data["content"] if b["type"] == "text")


def _post_with_retry(req, timeout, tries=5):
    """限流（429）、服务繁忙（529）、服务端错误（5xx）、超时和连接中断时等一会再试；其他错误直接抛出。"""
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504, 529) or i == tries - 1:
                raise
        except (TimeoutError, urllib.error.URLError, http.client.IncompleteRead, ConnectionError):
            if i == tries - 1:
                raise
        time.sleep(5 * 2 ** i)
