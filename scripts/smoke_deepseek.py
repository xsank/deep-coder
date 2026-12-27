"""Opt-in paid smoke test. Sends only public queries and an in-memory example PDF."""

import argparse
import asyncio
import json
import tempfile
from pathlib import Path

from deep_coder.agent.worker import Worker
from deep_coder.client import DeepSeekClient
from deep_coder.config import DEFAULT_BASE_URL, Config
from deep_coder.tools.base import create_default_registry


def sample_pdf():
    line = b"BT /F1 20 Tf 58 620 Td (Build id: ALPHA-937. Timeout: 45 seconds.) Tj ET"
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources "
        b"<< /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(line) + line + b"\nendstream",
    ]
    pdf = b"%PDF-1.5\n"
    rows = b"xref\n0 6\n0000000000 65535 f \n"
    for i, item in enumerate(objs, 1):
        rows += b"%010d 00000 n \n" % len(pdf)
        pdf += b"%d 0 obj\n" % i + item + b"\nendobj\n"
    return pdf + rows + b"trailer\n<< /Root 1 0 R /Size 6 >>\nstartxref\n%d\n%%%%EOF\n" % len(pdf)


async def run():
    cfg = Config.load()
    if not cfg.has_api_key or cfg.model.base_url.rstrip("/") not in (
        DEFAULT_BASE_URL,
        DEFAULT_BASE_URL + "/v1",
    ):
        raise SystemExit("请先配置 DeepSeek 官方 API 地址与密钥。")
    cfg.web_allowed = cfg.documents_allowed = True
    cfg.agent.budget_cny = min(cfg.agent.budget_cny or 0.05, 0.05)
    cfg.model.max_tokens = min(cfg.model.max_tokens, 1024)
    client = DeepSeekClient(cfg)
    registry = create_default_registry()
    tests = [
        (
            "web_search",
            {"query": "DeepSeek OCR site:api-docs.deepseek.com", "max_results": 2},
            ["api-docs.deepseek.com"],
        ),
        (
            "web_search",
            {"query": "DeepSeek logo", "search_type": "text_to_image", "max_results": 2},
            ["图片 "],
        ),
        ("web_fetch", {"url": "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/"}, ["OCR"]),
        ("ocr", {"file_path": "sample.pdf"}, ["ALPHA-937", "45"]),
        (
            "parse_document",
            {"file_path": "sample.pdf", "question": "只输出构建编号和超时秒数。"},
            ["ALPHA-937", "45"],
        ),
    ]
    passed = True
    try:
        with tempfile.TemporaryDirectory() as folder:
            Worker(client, registry, cfg).set_cwd(folder)
            (Path(folder) / "sample.pdf").write_bytes(sample_pdf())
            for name, args, markers in tests:
                result = await registry.dispatch(name, json.dumps(args))
                ok = result.success and all(marker in result.content for marker in markers)
                passed &= ok
                reason = "" if result.success else result.content[:160]
                print(
                    name, args.get("search_type", ""), "PASS" if ok else "FAIL", reason, flush=True
                )
    finally:
        await client.aclose()
    print(client.usage.summary())
    if not passed or client.usage.pending_file_cleanup:
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        action="store_true",
        required=True,
        help="Call DeepSeek and pay for Search, Fetch, OCR, Files and Flash.",
    )
    parser.parse_args()
    asyncio.run(run())
