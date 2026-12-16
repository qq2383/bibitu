#!/usr/bin/env python3
"""i18n 词条校验：源码 T() 调用 vs 所有语言包。

用法（在仓库根目录）：
    python scripts/i18n_check.py                  # 校验，缺词条/占位符不符返回 1
    python scripts/i18n_check.py --strict         # 真死词条也算失败（动态引用不算）
    python scripts/i18n_check.py --json           # 机读输出
    python scripts/i18n_check.py --template ja_JP # 生成全量空值模板到 lang/ja_JP.json
    python scripts/i18n_check.py --export zh_CN    # 导出双语对照 TSV 到 stdout
    python scripts/i18n_check.py --export zh_CN --out table.tsv

不依赖 PySide6 / 第三方库，可直接放进 CI。

合并规则跟 core/i18n.py 一致：
- 壳 lang/<code>.json 优先；插件 plugins/*/lang/<code>.json 只补缺
- "_" 开头的是元数据，不算词条
- "_base" 指向的语言先合进来，自己优先

词条分三类：
- 静态：源码里直接写 T("...") 的字面量
- 动态：T(变量) 间接引用 —— 静态扫描看不到，靠"英文原文在源码/配置字面量里出现过"识别，
  --strict 不会把它们算成多余
- 真死：代码里任何地方都找不到这个字符串，可以安全删除
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

SOURCE = "en_US"
CODE_RE = re.compile(r"^[a-z]{2,3}(?:_[A-Za-z]{2,4})?$")
META_PREFIX = "_"
# 占位符：{name} / {pos:.2f} / {name!r}，不把 {{ }} 转义算进来
PH_RE = re.compile(r"(?<!\{)\{([^{}]+)\}(?!\})")


def _fields(s: str) -> set[str]:
    """取 format 占位符的字段名（去掉 :spec 和 !conv）。"""
    out = set()
    for raw in PH_RE.findall(s):
        name = re.split(r"[!:\[.]", raw, maxsplit=1)[0]
        if name:
            out.add(name)
    return out


def _is_t_call(node: ast.Call) -> bool:
    fn = node.func
    return (isinstance(fn, ast.Name) and fn.id == "T") or (
        isinstance(fn, ast.Attribute) and fn.attr == "T"
        and isinstance(fn.value, ast.Name) and fn.value.id == "i18n"
    )


def extract_source(root: Path):
    """返回 (key -> [(relpath, line)]), 动态调用列表, 扫描文件数, 源码/配置字面量集合。"""
    keys: dict[str, list[str]] = {}
    dynamic: list[str] = []
    literals: set[str] = set()
    scanned = 0
    for sub in ("core", "plugins", "apps"):
        for path in sorted((root / sub).rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            scanned += 1
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (OSError, SyntaxError) as e:
                dynamic.append(f"{path.relative_to(root)}: 解析失败 {e}")
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    literals.add(node.value)
                if not isinstance(node, ast.Call):
                    continue
                if not _is_t_call(node) or not node.args:
                    continue
                arg = node.args[0]
                where = f"{path.relative_to(root).as_posix()}:{node.lineno}"
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    keys.setdefault(arg.value, []).append(where)
                else:
                    dynamic.append(f"{where}: 非字面量参数，无法静态检查")
    # 配置里的字符串（manifest 的 title/name 等会被 T(CFG.title) 间接引用）
    cfg_files = list(root.glob("*.json")) + list((root / "apps").rglob("*.json"))
    cfg_files += list((root / "plugins").glob("*/manifest.json"))
    for path in cfg_files:
        if "lang" in path.parts or "__pycache__" in path.parts:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue

        def walk(o):
            if isinstance(o, str):
                literals.add(o)
            elif isinstance(o, dict):
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)

        walk(data)
    return keys, dynamic, scanned, literals


def collect_packs(root: Path):
    """返回 {code: {"meta": dict, "entries": {key: [(file, value)]}}}。

    按文件顺序：壳优先，插件补缺 —— 与 i18n.scan() 的合并方向一致。
    """
    packs: dict[str, dict] = {}
    dirs = [(root / "lang", "shell")]
    dirs += [(d, "plugin") for d in sorted((root / "plugins").glob("*/lang")) if d.is_dir()]
    for d, kind in dirs:
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.json")):
            if f.name.startswith(META_PREFIX):
                continue
            code = f.stem
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                print(f"[warn] 跳过坏包 {f.relative_to(root)}: {e}", file=sys.stderr)
                continue
            if not isinstance(data, dict):
                continue
            slot = packs.setdefault(code, {"meta": {}, "entries": {}})
            for k, v in data.items():
                if k.startswith(META_PREFIX):
                    if kind == "shell" or META_PREFIX + "name" not in slot["meta"]:
                        slot["meta"][k] = v
                elif isinstance(v, str) and v:
                    slot["entries"].setdefault(k, []).append(
                        (f.relative_to(root).as_posix(), v))
    return packs


def merged_for(code: str, packs: dict, depth: int = 0):
    """按 _base 链合并，返回 (table, 链上的 code 列表)。"""
    slot = packs.get(code)
    if slot is None:
        return {}, []
    table = {k: v[0][1] for k, v in slot["entries"].items()}
    chain = [code]
    base = slot["meta"].get(META_PREFIX + "base")
    if isinstance(base, str) and base and base != code and base in packs and depth < 3:
        bt, bchain = merged_for(base, packs, depth + 1)
        for k, v in bt.items():
            table.setdefault(k, v)
        chain += bchain
    return table, chain


def build_report(root: Path):
    src_keys, dynamic, scanned, literals = extract_source(root)
    packs = collect_packs(root)
    src_set = set(src_keys)

    report = {
        "source_keys": len(src_keys),
        "source_files": scanned,
        "languages": {},
        "dynamic_calls": dynamic,
        "problems": [],
        "warnings": [],
    }

    for code in sorted(packs):
        table, chain = merged_for(code, packs)
        have = set(table)
        missing = sorted(src_set - have)
        extra = sorted(have - src_set)
        # 英文原文出现在源码/配置字面量里 → 很可能是 T(变量) 间接引用，不能删
        extra_dynamic = sorted(k for k in extra if k in literals)
        extra_dead = sorted(k for k in extra if k not in literals)
        conflicts = [k for k, v in packs[code]["entries"].items()
                     if len({val for _, val in v}) > 1]
        # 占位符一致性：译文必须保留原文的 {占位符}
        bad_ph = []
        for k, v in table.items():
            if not _fields(k) and not _fields(v):
                continue
            if _fields(k) != _fields(v):
                bad_ph.append({
                    "key": k,
                    "translation": v,
                    "expected": sorted(_fields(k)),
                    "got": sorted(_fields(v)),
                })
        report["languages"][code] = {
            "meta_name": packs[code]["meta"].get(META_PREFIX + "name", ""),
            "chain": chain,
            "entries": len(table),
            "missing": missing,
            "extra": extra,
            "extra_dynamic": extra_dynamic,
            "extra_dead": extra_dead,
            "conflicts": conflicts,
            "bad_placeholders": bad_ph,
            "source_language": code == SOURCE,
        }
    return report, src_keys, packs, literals


def check(root: Path, strict: bool = False, as_json: bool = False) -> int:
    report, src_keys, packs, _ = build_report(root)
    fail = False

    for code, r in report["languages"].items():
        if code == SOURCE:
            if r["extra"]:
                report["problems"].append(f"{code}: 源语言包不应有词条（{len(r['extra'])} 条）")
                fail = True
            continue
        if r["missing"]:
            report["problems"].append(f"{code}: 缺失 {len(r['missing'])} 条")
            fail = True
        if r["bad_placeholders"]:
            report["problems"].append(
                f"{code}: 占位符不一致 {len(r['bad_placeholders'])} 条")
            fail = True
        if r["conflicts"]:
            report["warnings"].append(
                f"{code}: 译文冲突 {len(r['conflicts'])} 条（壳优先，插件那份不生效）")
        if r["extra_dead"] and strict:
            report["problems"].append(f"{code}: 真死词条 {len(r['extra_dead'])} 条")
            fail = True
        if r["extra_dynamic"]:
            report["warnings"].append(
                f"{code}: 动态引用词条 {len(r['extra_dynamic'])} 条（源码字面量命中，勿删）")

    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1 if fail else 0

    print(f"源码词条 {len(src_keys)} 条（扫描 {report['source_files']} 文件）"
          f"| 语言包 {len(packs)} 门")
    for code, r in report["languages"].items():
        tag = " [源语言]" if r["source_language"] else ""
        chain = f" base={'>'.join(r['chain'][1:])}" if len(r["chain"]) > 1 else ""
        print(f"  {code:<10} 词条 {r['entries']:>4} | 缺 {len(r['missing']):>3} "
              f"| 动态 {len(r['extra_dynamic']):>3} | 死 {len(r['extra_dead']):>3} "
              f"| 占位符错 {len(r['bad_placeholders']):>2} | 冲突 {len(r['conflicts']):>2}"
              f"{tag}{chain}")
        if r["source_language"]:
            continue
        for k in r["missing"][:10]:
            print(f"    - 缺: {k[:70]!r}")
            for w in src_keys.get(k, [])[:2]:
                print(f"        {w}")
        for b in r["bad_placeholders"][:6]:
            print(f"    ! 占位符: {b['key'][:50]!r} 期望 {b['expected']} 实得 {b['got']}")
        for k in r["extra_dead"][:6]:
            print(f"    x 死: {k[:70]!r}")
        for k in r["conflicts"][:6]:
            print(f"    ! 冲突: {k[:70]!r}")
    if report["dynamic_calls"]:
        print(f"  动态 T() 调用 {len(report['dynamic_calls'])} 处（未计入静态词条）:")
        for w in report["dynamic_calls"][:8]:
            print(f"    ? {w}")
    if report["warnings"]:
        print("\nWARN:")
        for w in report["warnings"]:
            print("  " + w)
    if report["problems"]:
        print("\nFAIL:")
        for p in report["problems"]:
            print("  " + p)
    else:
        print("\nOK: 所有非源语言包词条齐全、占位符一致")
    return 1 if fail else 0


def live_keys(root: Path):
    """活词条 = 静态 T() 字面量 + 现有包里的动态引用词条（新语言模板要覆盖全）。"""
    report, src_keys, _, _ = build_report(root)
    keys = set(src_keys)
    for code, r in report["languages"].items():
        if code == SOURCE:
            continue
        keys.update(r["extra_dynamic"])
    return sorted(keys), len(src_keys)


def make_template(root: Path, code: str) -> int:
    keys, n_src = live_keys(root)
    out = root / "lang" / f"{code}.json"
    if out.exists():
        print(f"已存在: {out}", file=sys.stderr)
        return 1
    if not CODE_RE.match(code):
        print(f"不是合法语言代码（例: ja_JP / pt_BR）: {code}", file=sys.stderr)
        return 1
    data = {
        "_name": "Language name in its own words",
        "_version": 1,
        "_base": "",
        "_author": "",
        "_readme": "Left side is the English source string (do not change); right side is the translation. Keep {placeholders} exactly as they are. Missing entries fall back to English (or _base).",
    }
    data.update({k: "" for k in keys})
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已生成 {out.relative_to(root)}（{len(keys)} 条 = 静态 {n_src} + 动态 {len(keys) - n_src}，填值即可用）")
    return 0


def export_table(root: Path, code: str, out: str | None) -> int:
    """导出双语对照（TSV，csv 转义）：key / translation / 是否缺失。"""
    import csv
    import io

    report, src_keys, packs, _ = build_report(root)
    if code not in packs:
        print(f"没有这个语言包: {code}；现有: {', '.join(sorted(packs))}", file=sys.stderr)
        return 1
    table, _ = merged_for(code, packs)
    keys = sorted(set(src_keys) | set(table))
    buf = io.StringIO(newline="")
    w = csv.writer(buf, delimiter="\t", lineterminator="\n")
    w.writerow(["key", "translation", "missing"])
    for k in keys:
        v = table.get(k, "")
        w.writerow([k, v, "" if v else "MISSING"])
    text = buf.getvalue()
    if out:
        p = Path(out)
        p.write_text(text, encoding="utf-8")
        print(f"已导出 {len(keys)} 条到 {p}")
    else:
        sys.stdout.write(text)
    return 0


def main() -> int:
    # 英文 Windows runner（GitHub Actions）控制台编码是 cp1252，本脚本会打印
    # 中文/日文/韩文/俄文，不强制 UTF-8 会 UnicodeEncodeError 退出 1。
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent,
                    help="仓库根目录，默认脚本上级目录")
    ap.add_argument("--strict", action="store_true", help="真死词条也算失败")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--template", metavar="CODE", help="生成 lang/<CODE>.json 空值模板")
    ap.add_argument("--export", metavar="CODE", help="导出该语言的 key/译文 TSV")
    ap.add_argument("--out", metavar="FILE", help="--export 的输出文件（省略则打到 stdout）")
    args = ap.parse_args()
    root = args.root.resolve()
    if not (root / "core" / "i18n.py").exists():
        print(f"不是 bibitu 仓库根目录: {root}", file=sys.stderr)
        return 2
    if args.template:
        return make_template(root, args.template)
    if args.export:
        return export_table(root, args.export, args.out)
    return check(root, strict=args.strict, as_json=args.json)


if __name__ == "__main__":
    raise SystemExit(main())
