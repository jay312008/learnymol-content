#!/usr/bin/env python3
"""
LearnyMol Open-Knowledge Content Builder
Populates jay312008/learnymol-content with:
  - Full structured study notes from Wikipedia (CC BY-SA 4.0) for all 44 subjects (O-Level, A-Level, University)
  - Compressed educational diagrams (JPEG q=72, max 600px wide, deduplicated in diagrams/)
  - Per-subject bundle.json (1-tap offline download) + per-lesson <lessonId>.json + master index.json
"""

import concurrent.futures
import hashlib
import io
import json
import os
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from PIL import Image

CATALOG_PATH = "/tmp/learnymol_catalog_dump.json"
REPO_ROOT = "/home/antigravity/jay312008/learnymol-content"
SUBJECTS_DIR = os.path.join(REPO_ROOT, "subjects")
DIAGRAMS_DIR = os.path.join(REPO_ROOT, "diagrams")

USER_AGENT = "LearnyMolOpenEducation/1.0 (https://github.com/jay312008/learnymol-content)"

SKIP_SECTIONS = {
    "see also",
    "references",
    "external links",
    "further reading",
    "notes",
    "bibliography",
    "citations",
    "sources",
    "footnotes",
    "gallery",
    "works cited",
    "explanatory notes",
}

SUP_MAP = str.maketrans("0123456789+-=()nix", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱˣ")
SUB_MAP = str.maketrans("0123456789+-=()aehijklmnoprstuvx", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ")


def format_math_text(text: str) -> str:
    if not text:
        return ""
    s = str(text)
    # Remove MediaWiki math display blocks noise and raw LaTeX delimiters
    s = re.sub(r"\{\\displaystyle\s*", "", s)
    s = s.replace("$$", "").replace("\\(", "").replace("\\)", "")
    s = re.sub(r"\\text\{([^}]*)\}", r"\1", s)
    s = re.sub(r"\\mathrm\{([^}]*)\}", r"\1", s)
    s = re.sub(r"\\mathbf\{([^}]*)\}", r"\1", s)
    s = re.sub(r"\\left|\\right", "", s)
    s = s.replace("**", "")
    # Square roots & fractions
    for _ in range(2):
        s = re.sub(r"\\sqrt\{([^{}]+)\}", lambda m: f"√({m.group(1).strip()})", s)
    for _ in range(2):
        s = re.sub(
            r"\\d?frac\{([^{}]+)\}\{([^{}]+)\}",
            lambda m: f"({m.group(1).strip()}) / ({m.group(2).strip()})",
            s,
        )
    # Common symbols
    replacements = [
        (r"\\times\b|\\cdot\b", "×"),
        (r"\\div\b", "÷"),
        (r"\\pm\b", "±"),
        (r"\\leq?\b", "≤"),
        (r"\\geq?\b", "≥"),
        (r"\\neq?\b", "≠"),
        (r"\\approx\b", "≈"),
        (r"\\infty\b", "∞"),
        (r"\\rightarrow\b|\\to\b", "→"),
        (r"\\Rightarrow\b", "⇒"),
        (r"\\pi\b", "π"),
        (r"\\theta\b", "θ"),
        (r"\\alpha\b", "α"),
        (r"\\beta\b", "β"),
        (r"\\gamma\b", "γ"),
        (r"\\Delta\b", "Δ"),
        (r"\\delta\b", "δ"),
        (r"\\lambda\b", "λ"),
        (r"\\mu\b", "μ"),
        (r"\\Omega\b", "Ω"),
        (r"\\omega\b", "ω"),
        (r"\\sigma\b", "σ"),
    ]
    for rx, rep in replacements:
        s = re.sub(rx, rep, s)
    s = re.sub(r"\^\{([^{}]+)\}", lambda m: m.group(1).strip().translate(SUP_MAP), s)
    s = re.sub(r"_\{([^{}]+)\}", lambda m: m.group(1).strip().translate(SUB_MAP), s)
    s = re.sub(r"\^([0-9]+)", lambda m: m.group(1).translate(SUP_MAP), s)
    s = re.sub(r"([A-Za-z0-9)])_([0-9]+)", lambda m: m.group(1) + m.group(2).translate(SUB_MAP), s)
    s = re.sub(r"([A-Za-z0-9)\u2070-\u209F²³¹πθ])\s*\*\s*([A-Za-z0-9(√πθ])", r"\1 × \2", s)
    s = re.sub(r"\s->\s", " → ", s)
    # Clean stray whitespace
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def http_get_json(url: str, timeout: int = 12):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def download_and_compress_diagram(img_url: str) -> str | None:
    if not img_url:
        return None
    # Skip SVG/icon files that don't convert cleanly or tiny wiki icons
    lower = img_url.lower()
    if any(bad in lower for bad in ["question_book", "ambox", "wiki_letter", "stub", "edit-clear", "disambig"]):
        return None
    url_hash = hashlib.sha1(img_url.encode("utf-8")).hexdigest()[:14]
    rel_path = f"diagrams/{url_hash}.jpg"
    abs_path = os.path.join(REPO_ROOT, rel_path)
    if os.path.exists(abs_path) and os.path.getsize(abs_path) > 1000:
        return rel_path
    try:
        req = urllib.request.Request(img_url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=12) as resp:
            raw = resp.read()
        if len(raw) < 1500 or len(raw) > 8_000_000:
            return None
        im = Image.open(io.BytesIO(raw))
        if im.width < 120 or im.height < 80:
            return None
        # Convert transparent PNG/RGBA onto clean white canvas for JPEG
        if im.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", im.size, (255, 255, 255))
            if im.mode == "P":
                im = im.convert("RGBA")
            bg.paste(im, mask=im.split()[-1] if im.mode in ("RGBA", "LA") else None)
            im = bg
        elif im.mode != "RGB":
            im = im.convert("RGB")
        max_w = 560
        if im.width > max_w:
            new_h = max(1, int(im.height * (max_w / im.width)))
            im = im.resize((max_w, new_h), Image.Resampling.LANCZOS)
        os.makedirs(DIAGRAMS_DIR, exist_ok=True)
        im.save(abs_path, format="JPEG", quality=70, optimize=True, progressive=True)
        return rel_path
    except Exception:
        return None


def fetch_wikipedia_article(topic_title: str, subject_name: str):
    clean_topic = re.sub(r"^foundations\s+of\s+", "", topic_title, flags=re.I).strip()
    clean_subj = re.sub(r"\s*\([^)]*\)\s*", "", subject_name).strip()
    queries = [
        f"{clean_topic} {clean_subj}",
        clean_topic.split(":")[0].split("—")[0].strip(),
    ]
    for q in queries:
        if not q or len(q) < 3:
            continue
        params = urllib.parse.urlencode(
            {
                "action": "query",
                "generator": "search",
                "gsrsearch": q,
                "gsrlimit": 1,
                "prop": "extracts|pageimages|info",
                "explaintext": 1,
                "exsectionformat": "wiki",
                "inprop": "url",
                "pithumbsize": 600,
                "format": "json",
            }
        )
        try:
            data = http_get_json(f"https://en.wikipedia.org/w/api.php?{params}")
            pages = data.get("query", {}).get("pages", {})
            if not pages:
                continue
            page = next(iter(pages.values()))
            extract = (page.get("extract") or "").strip()
            if len(extract) < 250:
                continue
            return {
                "wikiTitle": page.get("title", clean_topic),
                "wikiUrl": page.get("fullurl", ""),
                "extract": extract,
                "thumbUrl": (page.get("thumbnail") or {}).get("source", ""),
            }
        except Exception:
            continue
    return None


def parse_wiki_extract_to_notes(lesson_title: str, subject_name: str, level: str, article: dict):
    extract = article["extract"]
    # Split on == Heading == or === Subheading ===
    parts = re.split(r"\n(={2,3})\s*([^=\n]+?)\s*\1\n", extract)
    intro_raw = format_math_text(parts[0])
    # Keep up to 3 solid intro paragraphs (~1200 chars)
    intro_paras = [p.strip() for p in intro_raw.split("\n\n") if len(p.strip()) > 30]
    introduction = "\n\n".join(intro_paras[:3])[:1400].strip()

    sections = []
    i = 1
    while i + 2 < len(parts) and len(sections) < 8:
        heading = format_math_text(parts[i + 1]).strip()
        body_raw = format_math_text(parts[i + 2]).strip()
        i += 3
        if not heading or heading.lower() in SKIP_SECTIONS:
            continue
        if len(body_raw) < 90:
            continue
        # Keep rich readable content per section (up to ~1400 chars per section -> ~1,500-2,000 words total!)
        paras = [p.strip() for p in body_raw.split("\n\n") if len(p.strip()) > 25]
        body = "\n\n".join(paras[:4])[:1450].strip()
        if len(body) >= 80:
            sections.append({"heading": heading, "body": body})

    # Fallback if article had no subheadings: split intro into structured chunks
    if not sections and len(intro_raw) > 200:
        chunks = [p.strip() for p in intro_raw.split("\n\n") if len(p.strip()) > 40]
        for idx, ch in enumerate(chunks[1:5], start=1):
            sections.append({"heading": f"Core Concept {idx}", "body": ch[:1200]})
        if not sections:
            sections.append({"heading": "Core Overview", "body": intro_raw[:1400]})

    # Build crisp objectives & summary points from section headings
    objectives = [f"Understand {s['heading']} in the context of {level} {subject_name}." for s in sections[:4]]
    if not objectives:
        objectives = [f"Master the core {level} {subject_name} concepts of {lesson_title}."]

    summary_points = []
    for s in sections[:5]:
        first_sent = re.split(r"(?<=[.!?])\s+", s["body"])[0].strip()
        if 30 <= len(first_sent) <= 220:
            summary_points.append(f"{s['heading']}: {first_sent}")

    diagram_rel = download_and_compress_diagram(article.get("thumbUrl", ""))
    diagram_obj = None
    if diagram_rel:
        diagram_obj = {
            "path": diagram_rel,
            "title": article["wikiTitle"],
            "attribution": "Wikimedia Commons / Wikipedia (CC BY-SA 4.0)",
        }

    return {
        "title": lesson_title,
        "subject": subject_name,
        "level": level,
        "introduction": introduction,
        "objectives": objectives,
        "sections": sections,
        "summaryPoints": summary_points,
        "referenceSource": f"Wikipedia: {article['wikiTitle']} (CC BY-SA 4.0)",
        "sourceTitle": article["wikiTitle"],
        "sourceUrl": article["wikiUrl"],
        "diagram": diagram_obj,
    }


def build_single_lesson(task):
    subject_id, subject_name, level, lesson_id, lesson_title = task
    out_dir = os.path.join(SUBJECTS_DIR, subject_id)
    out_path = os.path.join(out_dir, f"{lesson_id}.json")
    # Resume-friendly: skip if already built with valid sections
    if os.path.exists(out_path) and os.path.getsize(out_path) > 300:
        try:
            with open(out_path, "r", encoding="utf-8") as f:
                existing = json.load(f)
            if existing.get("sections"):
                return (subject_id, lesson_id, existing, True)
        except Exception:
            pass

    article = fetch_wikipedia_article(lesson_title, subject_name)
    if article:
        note = parse_wiki_extract_to_notes(lesson_title, subject_name, level, article)
    else:
        note = {
            "title": lesson_title,
            "subject": subject_name,
            "level": level,
            "introduction": f"Structured {level} {subject_name} study guide for {lesson_title}.",
            "objectives": [f"Understand the core principles and exam applications of {lesson_title}."],
            "sections": [
                {
                    "heading": "Core Principles",
                    "body": f"Review the key definitions, laws, and worked examples for {lesson_title} in {level} {subject_name}.",
                }
            ],
            "summaryPoints": [f"Focus on exact {level} definitions and exam terminology for {lesson_title}."],
            "referenceSource": "LearnyMol Open Syllabus Guide",
            "sourceTitle": lesson_title,
            "sourceUrl": "",
            "diagram": None,
        }

    os.makedirs(out_dir, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(note, f, ensure_ascii=False, separators=(",", ":"))
    return (subject_id, lesson_id, note, False)


def main():
    t0 = time.time()
    with open(CATALOG_PATH, "r", encoding="utf-8") as f:
        catalog = json.load(f)

    os.makedirs(SUBJECTS_DIR, exist_ok=True)
    os.makedirs(DIAGRAMS_DIR, exist_ok=True)

    tasks = []
    for sub in catalog:
        for top in sub["topics"]:
            for les in top["lessons"]:
                tasks.append((sub["id"], sub["name"], sub["level"], les["id"], les["title"]))

    print(f"Building {len(tasks)} lessons across {len(catalog)} subjects...", flush=True)

    results_by_subject = {sub["id"]: {} for sub in catalog}
    done = 0
    wiki_hits = 0
    diag_hits = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        futures = [ex.submit(build_single_lesson, t) for t in tasks]
        for fut in concurrent.futures.as_completed(futures):
            sid, lid, note, cached = fut.result()
            results_by_subject[sid][lid] = note
            done += 1
            if note.get("sourceUrl"):
                wiki_hits += 1
            if note.get("diagram"):
                diag_hits += 1
            if done % 100 == 0 or done == len(tasks):
                elapsed = time.time() - t0
                print(
                    f"  Progress: {done}/{len(tasks)} ({wiki_hits} wiki articles, {diag_hits} diagrams) in {elapsed:.1f}s",
                    flush=True,
                )

    # Write per-subject bundle.json + master index.json
    master_index = {
        "version": 1,
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "license": "CC BY-SA 4.0 (Wikipedia & Wikimedia Commons Contributors)",
        "subjects": [],
    }

    for sub in catalog:
        sid = sub["id"]
        lessons_map = results_by_subject[sid]
        bundle = {
            "subjectId": sid,
            "name": sub["name"],
            "level": sub["level"],
            "version": 1,
            "lessonCount": len(lessons_map),
            "lessons": lessons_map,
        }
        bundle_path = os.path.join(SUBJECTS_DIR, sid, "bundle.json")
        os.makedirs(os.path.dirname(bundle_path), exist_ok=True)
        with open(bundle_path, "w", encoding="utf-8") as f:
            json.dump(bundle, f, ensure_ascii=False, separators=(",", ":"))
        bundle_size = os.path.getsize(bundle_path)
        diag_count = sum(1 for n in lessons_map.values() if n.get("diagram"))
        master_index["subjects"].append(
            {
                "id": sid,
                "name": sub["name"],
                "level": sub["level"],
                "lessonCount": len(lessons_map),
                "diagramCount": diag_count,
                "bundleSizeBytes": bundle_size,
            }
        )

    with open(os.path.join(REPO_ROOT, "index.json"), "w", encoding="utf-8") as f:
        json.dump(master_index, f, ensure_ascii=False, indent=2)

    print(f"DONE in {time.time() - t0:.1f}s! Wiki hits: {wiki_hits}/{len(tasks)}, Diagrams: {diag_hits}", flush=True)


if __name__ == "__main__":
    main()
