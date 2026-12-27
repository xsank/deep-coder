"""Offline structural checks on complete generated documents."""

from __future__ import annotations

import math
import re
from xml.etree import ElementTree

from deep_coder.agent.drafts import DraftError
from deep_coder.agent.task import Plan


def svg_evidence(content: str, requirements: str) -> str:
    """Check a static drawing without launching a browser or executing its content."""
    if re.search(r"<!DOCTYPE|<!ENTITY|<\?xml-stylesheet", content, re.I):
        raise DraftError("SVG 包含不支持的外部声明。", "invalid_artifact")
    try:
        svg = ElementTree.fromstring(content)
    except (ElementTree.ParseError, ValueError, LookupError) as exc:
        raise DraftError("SVG 无法解析，请生成完整、合法的 XML。", "invalid_artifact") from exc
    if svg.tag != "{http://www.w3.org/2000/svg}svg":
        raise DraftError("SVG 根元素或标准命名空间不正确。", "invalid_artifact")
    drawing = re.search(r"绘制|画一|画个|画\s*svg|svg.{0,12}画|\bdraw\b", requirements, re.I)
    if drawing or re.search(r"viewBox|自包含|self[- ]contained", requirements, re.I):
        try:
            parts = [float(n) for n in re.split(r"[\s,]+", svg.get("viewBox", "").strip())]
            valid = len(parts) == 4 and all(math.isfinite(n) for n in parts) and min(parts[2:]) > 0
        except ValueError:
            valid = False
        if not valid:
            raise DraftError("SVG 缺少有效的 viewBox。", "invalid_artifact")
    static = re.search(
        r"自包含|独立文件|(?:禁止|不能|不要|不含|无|不得).{0,24}(?:外|脚本|script)|"
        r"self[- ]contained|no external",
        requirements,
        re.I,
    )
    if static or (drawing and not re.search(r"交互|互动|interactive", requirements, re.I)):
        for node in svg.iter():
            tag = node.tag.rsplit("}", 1)[-1].lower()
            if tag in {"script", "foreignobject"}:
                raise DraftError("自包含 SVG 不应含脚本或外嵌文档。", "invalid_artifact")
            styles = [node.text or ""] if tag == "style" else []
            for key, value in node.attrib.items():
                key = key.rsplit("}", 1)[-1].lower()
                if key.startswith("on") or (
                    key in {"href", "src", "base"} and not value.strip().startswith("#")
                ):
                    raise DraftError("自包含 SVG 含事件或外部引用。", "invalid_artifact")
                styles.append(value)
            for css in styles:
                if re.search(r"@import|javascript\s*:|url\s*\((?!\s*['\"]?#)", css, re.I):
                    raise DraftError("自包含 SVG 含脚本或外部资源。", "invalid_artifact")
    return (
        f"SVG 结构校验通过，共 {sum(1 for _ in svg.iter())} 个元素，{len(content.encode())} 字节。"
    )


def output_evidence(
    plan: Plan, previous: tuple[Plan, ...], files: dict[str, str | None], request: str
) -> str:
    targets = {t.output_path for p in (*previous, plan) for t in p.tasks if t.output_path}
    proofs = []
    for name, content in files.items():
        if name in targets and name.lower().endswith(".svg"):
            requirements = "\n".join(
                [
                    request,
                    *(
                        t.description
                        for p in (*previous, plan)
                        for t in p.tasks
                        if t.output_path == name
                    ),
                ]
            )
            proofs.append(f"{name} · {svg_evidence(content or '', requirements)}")
    return "\n".join(proofs)
