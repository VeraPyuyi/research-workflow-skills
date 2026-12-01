"""Post-edit consistency and build gate for LaTeX manuscripts (stdlib-first).

Checks terminology consistency, acronym first-use definitions, cross-reference
self-ranges, duplicate display equations, prose-vs-table numeric agreement,
unresolved references/citations, placeholders, internal workflow leaks,
submission hygiene, multi-round audit scars, and PDF float drift.

Safe deterministic auto-fixes (``--fix``) back up original files under
``PAPER_DIR/.gate_backup/<timestamp>/`` with an atomic rollback receipt.
Lean-style ``% gate-sorry: <check> — <reason>`` comments turn acknowledged
drafting gaps into counted sorries until ``--no-sorry`` freezes the submission.
"""

import argparse
from dataclasses import dataclass, field
import datetime as dt
from difflib import SequenceMatcher
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tarfile
import zipfile


sys.dont_write_bytecode = True

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
from process_leak import find_latex_process_leaks  # noqa: E402


ENV_MASK = r"equation|align|gather|multline|eqnarray|algorithmic|tabular|verbatim"
MASK_RES = [
    re.compile(r"(?<!\\)%[^\n]*"),
    re.compile(r"\\begin\{(" + ENV_MASK + r")\*?\}.*?\\end\{\1\*?\}", re.S),
    re.compile(r"\\\[.*?\\\]", re.S),
    re.compile(r"\$\$.*?\$\$", re.S),
    re.compile(r"(?<!\\)\$.*?(?<!\\)\$", re.S),
    re.compile(
        r"\\(?:label|ref|eqref|cref|Cref|autoref|cite[pt]?|citeyear|citeauthor|"
        r"includegraphics|url|href|texttt|input|include|bibliography\w*)\*?(?:\[[^\]]*\])?\{[^}]*\}"
    ),
    re.compile(r"\\[A-Za-z]+"),
]
TERM_MASK_RES = MASK_RES[:5] + [
    re.compile(r"\\\(.*?\\\)", re.S),
    re.compile(r"\\verb\*?([^\w\s]).*?\1"),
    re.compile(
        r"\\(?:label|ref|eqref|cref|Cref|autoref|cite[pt]?|citeyear|citeauthor|"
        r"includegraphics|url|href|input|include|bibliography\w*)\*?(?:\[[^\]]*\])?\{[^}]*\}"
    ),
]
ACR_RE = re.compile(r"\b[A-Z][A-Z0-9]{1,7}s?\b")
DEFAULT_WHITELIST = set(
    """PSNR SSIM MAC MACs FLOP FLOPs GPU GPUs CPU CUDA RGB FP16 FP32 FP64 BF16 TF32 IEEE RTX
    FFT FFTs CNN CNNs MLP MLPs ICML ICLR CVPR ICCV ECCV AAAI IJCAI TPAMI NeurIPS SO AI ID OOD
    SGD TBD TODO URL PDF LLM LLMs RNN RNNs LSTM GRU RMS ODE ODEs PDE PDEs SSM SSMs USA UK API
    JSON SOTA HDR SiLU ReLU GELU MSE MAE RMSE AUC ROC CI""".split()
)


@dataclass
class Src:
    path: Path
    scope: str  # abstract | body | back
    text: str
    orig: str = ""


@dataclass
class AppliedEdit:
    path: Path
    start: int
    end: int
    kind: str
    before: str
    after: str


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    sorries: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    infos: list[str] = field(default_factory=list)
    fixes: list[str] = field(default_factory=list)
    edits: list[AppliedEdit] = field(default_factory=list)

    def replace(self, src: Src, start: int, end: int, new: str, kind: str) -> None:
        delta = len(new) - (end - start)
        for edit in self.edits:
            if edit.path != src.path or edit.end <= start:
                continue
            if edit.start >= end:
                edit.start += delta
                edit.end += delta
            else:
                edit.start = min(start, edit.start)
                edit.end = max(start + len(new), edit.end + delta)
        self.edits.append(
            AppliedEdit(src.path, start, start + len(new), kind, src.text[start:end], new)
        )
        src.text = src.text[:start] + new + src.text[end:]


def masked(text: str, rxs=None, fill: str = " ") -> str:
    out = list(text)
    for rx in rxs or MASK_RES:
        for match in rx.finditer(text):
            for idx in range(match.start(), match.end()):
                out[idx] = fill
    return "".join(out)


def line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def load_config(paper: Path, config_path: Path | None = None) -> dict:
    target = config_path or (paper / "paper_gate.json")
    if target.is_file():
        cfg = json.loads(target.read_text(encoding="utf-8-sig"))
    else:
        cfg = {}
    if "main_tex" not in cfg:
        if (paper / "main.tex").is_file():
            cfg["main_tex"] = "main.tex"
        else:
            candidates = sorted(p.name for p in paper.glob("*.tex"))
            if len(candidates) == 1:
                cfg["main_tex"] = candidates[0]
            else:
                raise ValueError("Specify main_tex in paper_gate.json or provide main.tex")
    return cfg


def load_sources(paper: Path, cfg: dict) -> list[Src]:
    main = paper / cfg["main_tex"]
    raw = main.read_text(encoding="utf-8")
    text = re.sub(r"(?<!\\)%[^\n]*", lambda m: " " * len(m.group(0)), raw)
    marker = text.find(cfg.get("main_text_end_marker", "\\label{main-text-end}"))
    a0, a1 = text.find("\\begin{abstract}"), text.find("\\end{abstract}")
    srcs: list[Src] = []
    for match in re.finditer(r"\\(?:input|include)\{([^}]+)\}", text):
        path = paper / match.group(1)
        if path.suffix != ".tex":
            path = path.with_suffix(".tex")
        if not path.exists():
            continue
        scope = (
            "abstract"
            if (a0 != -1 and a1 != -1 and a0 <= match.start() <= a1)
            else ("body" if marker < 0 or match.start() < marker else "back")
        )
        content = path.read_text(encoding="utf-8")
        srcs.append(Src(path, scope, content, content))
    if not srcs:
        srcs.append(Src(main, "body", raw, raw))
    return srcs


def case_like(src: str, repl: str) -> str:
    if src.isupper():
        return repl
    words = src.split()
    if len(words) > 1 and all(w[:1].isupper() for w in words if w[:1].isalpha()):
        return " ".join(w[:1].upper() + w[1:] if w.islower() else w for w in repl.split())
    if src[:1].isupper():
        return repl[:1].upper() + repl[1:]
    return repl


def term_key(text: str) -> str:
    return " ".join(text.split()).casefold()


def term_registry(cfg: dict) -> tuple[dict[str, str], dict[str, dict]]:
    aliases_map: dict[str, str] = {}
    for rule in cfg.get("terms", []):
        if (
            not isinstance(rule, (list, tuple))
            or len(rule) != 2
            or not all(isinstance(x, str) and x.strip() for x in rule)
        ):
            raise ValueError("each terms entry must contain a nonempty alias and canonical name")
        alias, canonical = rule
        key = term_key(alias)
        if key in aliases_map and aliases_map[key] != canonical:
            raise ValueError(f"two canonical names registered for '{alias}'")
        aliases_map[key] = canonical
    for key, value in list(aliases_map.items()):
        seen = {key}
        while (dest := term_key(value)) in aliases_map and aliases_map[dest] != value:
            if dest in seen:
                raise ValueError(f"cycle in approved terms at '{key}'")
            seen.add(dest)
            value = aliases_map[dest]
        aliases_map[key] = value
    contexts: dict[str, dict] = {}
    for phrase, record in cfg.get("term_context", {}).items():
        key = term_key(phrase)
        if not key or key in aliases_map or key in contexts:
            raise ValueError(f"ambiguous approved/contextual term '{phrase}'")
        if not isinstance(record, dict) or not all(
            isinstance(record.get(k), str) and record[k].strip() for k in ("canonical", "note")
        ):
            raise ValueError(f"term_context '{phrase}' needs a canonical name and a decision note")
        contexts[key] = record
    return aliases_map, contexts


def fix_terms(srcs: list[Src], cfg: dict, rep: Report, apply: bool) -> None:
    aliases_map, contexts = term_registry(cfg)
    protected = {term_key(p) for p in cfg.get("protect_phrases", [])}
    names = set(aliases_map) | set(contexts) | protected
    names.update(term_key(c) for c in (*aliases_map.values(), *cfg.get("acronyms", {}).values()))
    if not names:
        return
    gap = r"(?:[ \t]+|[ \t]*\r?\n[ \t]*)"
    choices = [
        gap.join(re.escape(w) for w in name.split())
        for name in sorted(names, key=lambda n: (-len(n), n))
        if name
    ]
    pattern = re.compile(r"(?<![\w-])(?:" + "|".join(choices) + r")(?![\w-])", re.I)
    observations: dict[str, list[str]] = {}
    display = {term_key(name): name for name in cfg.get("term_context", {})}
    for src in srcs:
        view = masked(src.text, TERM_MASK_RES, fill="\0")
        code = [m.span(1) for m in re.finditer(r"\\texttt\{([^{}]*)\}", src.text)]
        edits = []
        for match in pattern.finditer(view):
            if any(a <= match.start() and match.end() <= b for a, b in code):
                continue
            old = src.text[match.start() : match.end()]
            key = term_key(old)
            where = f"{src.path.name}:{line_of(src.text, match.start())}"
            if key in contexts:
                start = max(src.text.rfind("\n", 0, match.start()) + 1, match.start() - 45)
                end = src.text.find("\n", match.end(), match.end() + 65)
                sample = " ".join(src.text[start : (match.end() + 65 if end < 0 else end)].split())
                observations.setdefault(key, []).append(f'{where} "{sample}"')
            if key not in aliases_map:
                continue
            canon = aliases_map[key]
            if key in protected and term_key(canon) != key:
                continue
            new = canon if key == term_key(canon) else case_like(" ".join(old.split()), canon)
            if old == new:
                continue
            edits.append((match.start(), match.end(), new))
            rep.fixes.append(f"terms  {where}  '{old}' -> '{new}'")
            if not apply:
                rep.errors.append(f"terms  {where}: expected '{new}', run --fix")
        if apply:
            for start, end, new in reversed(edits):
                rep.replace(src, start, end, new, "terms")
    for key, sites in observations.items():
        item = contexts[key]
        rep.infos.append(
            f"term-context  '{display[key]}' / '{item['canonical']}': {item['note']} "
            f"(n={len(sites)}) " + " | ".join(sites[:2])
        )


def fix_acronyms(srcs: list[Src], cfg: dict, rep: Report, apply: bool) -> None:
    acrs = cfg.get("acronyms", {})
    white = DEFAULT_WHITELIST | set(cfg.get("acronym_whitelist", [])) | set(acrs)
    seen: dict[str, str] = {}
    for src in srcs:
        if src.scope == "back":
            continue
        mk = masked(src.text)
        for match in ACR_RE.finditer(mk):
            tok = match.group(0)
            if sum(c.isupper() for c in tok) >= 2 and tok not in white and tok.rstrip("s") not in white:
                seen.setdefault(tok, f"{src.path.name}:{line_of(src.text, match.start())}")
    for tok, where in seen.items():
        rep.warnings.append(
            f"acronym  {where}: '{tok}' is neither registered in paper_gate.json nor whitelisted"
        )
    for scope in ("abstract", "body"):
        group = [s for s in srcs if s.scope == scope]
        for acr, long_form in acrs.items():
            first = None
            for src in group:
                mk = masked(src.text)
                match = re.search(r"\b" + re.escape(acr) + r"s?\b", mk)
                if match:
                    first = (src, match)
                    break
            if not first:
                continue
            src, match = first
            pre = src.text[: match.end() + 12]
            defined = re.search(
                re.escape(long_form) + r"s?\s*\(\s*(?:\\texttt\{)?" + re.escape(acr) + r"s?\}?\s*[,)]",
                pre,
                re.I,
            ) or re.search(
                r"\b" + re.escape(acr) + r"s?\s*\(\s*" + re.escape(long_form),
                src.text[match.start() : match.end() + len(long_form) + 8],
                re.I,
            )
            earlier = "".join(x.text for x in group[: group.index(src)]) + src.text[: match.start()]
            if defined or re.search(
                re.escape(long_form) + r"s?\s*\(\s*(?:\\texttt\{)?" + re.escape(acr),
                earlier,
                re.I,
            ):
                continue
            tok = src.text[match.start() : match.end()]
            suffix_s = "s" if tok.endswith("s") and not long_form.endswith("s") else ""
            new = f"{long_form}{suffix_s} ({tok})"
            where = f"{src.path.name}:{line_of(src.text, match.start())}"
            rep.fixes.append(f"acronym  {where}  first {scope} use '{tok}' -> '{new}'")
            if apply:
                rep.replace(src, match.start(), match.end(), new, "acronym")
            else:
                rep.errors.append(
                    f"acronym  {where}: first {scope} use of {acr} is undefined, run --fix"
                )


def read_aux(paper: Path, cfg: dict) -> dict[str, tuple[str, str]]:
    aux = paper / (Path(cfg["main_tex"]).stem + ".aux")
    labels: dict[str, tuple[str, str]] = {}
    if aux.exists():
        aux_text = aux.read_text(encoding="utf-8", errors="ignore")
        for match in re.finditer(r"\\newlabel\{([^}]+)\}\{\{([^}]*)\}\{([^}]*)\}", aux_text):
            labels[match.group(1)] = (match.group(2), match.group(3))
    return labels


def fix_xref(srcs: list[Src], labels: dict, rep: Report, apply: bool) -> None:
    plural = {
        "Appendices": "Appendix",
        "Sections": "Section",
        "Tables": "Table",
        "Figures": "Figure",
    }
    rx = re.compile(
        r"\b(Appendices|Sections|Tables|Figures)(~|\s+)\\ref\{([^}]+)\}\s*(?:--|–|-|to)\s*\\ref\{([^}]+)\}"
    )
    for src in srcs:
        for match in reversed(list(rx.finditer(src.text))):
            a, b = labels.get(match.group(3)), labels.get(match.group(4))
            if not a or not b:
                continue
            same = (
                a[0].split(".")[0] == b[0].split(".")[0]
                if match.group(1) == "Appendices"
                else a[0] == b[0]
            )
            if same:
                new = f"{plural[match.group(1)]}~\\ref{{{match.group(3)}}}"
                where = f"{src.path.name}:{line_of(src.text, match.start())}"
                rep.fixes.append(
                    f"xref  {where}  '{match.group(0)}' -> '{new}' "
                    f"(both resolve to {a[0]}/{b[0]}; verify verb agreement)"
                )
                if apply:
                    rep.replace(src, match.start(), match.end(), new, "xref")
                else:
                    rep.errors.append(f"xref  {where}: self-range {match.group(0)}")


def check_refs(srcs: list[Src], labels: dict, paper: Path, cfg: dict, rep: Report) -> None:
    for src in srcs:
        for match in re.finditer(r"\\(?:ref|eqref|cref|Cref|autoref)\{([^}]+)\}", src.text):
            for key in match.group(1).split(","):
                if labels and key.strip() not in labels:
                    rep.errors.append(
                        f"ref  {src.path.name}:{line_of(src.text, match.start())}: label '{key.strip()}' not defined"
                    )
    log = paper / (Path(cfg["main_tex"]).stem + ".log")
    if log.exists():
        lt = log.read_text(encoding="utf-8", errors="ignore")
        for pat, kind in (
            (r"Citation `([^']+)' .*undefined", "citation"),
            (r"Reference `([^']+)' .*undefined", "reference"),
            (r"Label `([^']+)' multiply defined", "label multiply defined"),
        ):
            for key in sorted(set(re.findall(pat, lt))):
                rep.errors.append(f"latex  {kind}: {key}")
        if re.search(r"^! ", lt, re.M):
            rep.errors.append("latex  compile error in log")


def norm_eq(eq: str) -> str:
    eq = re.sub(r"\\label\{[^}]*\}|\\nonumber|\\notag", "", eq)
    eq = re.sub(r"\\[!,;:]|\\(?:big|Big|bigg|Bigg)[lr]?|\\left|\\right|\s+", "", eq)
    return eq.rstrip(",.")


def check_equations(srcs: list[Src], cfg: dict, rep: Report) -> None:
    allow = set(cfg.get("allow_duplicate_equations", []))
    eqs = []
    for src in srcs:
        if src.scope != "body":
            continue
        for match in re.finditer(r"\\begin\{(equation|align)\*?\}(.*?)\\end\{\1\*?\}", src.text, re.S):
            lab = re.search(r"\\label\{([^}]+)\}", match.group(2))
            eqs.append((src, match.start(), norm_eq(match.group(2)), lab.group(1) if lab else None))
    for i in range(len(eqs)):
        for j in range(i + 1, len(eqs)):
            a, b = eqs[i], eqs[j]
            if len(a[2]) < 20 or a[3] in allow or b[3] in allow:
                continue
            ratio = SequenceMatcher(None, a[2], b[2]).ratio()
            if ratio >= 0.92:
                rep.errors.append(
                    f"equation  {b[0].path.name}:{line_of(b[0].text, b[1])} duplicates "
                    f"{a[0].path.name}:{line_of(a[0].text, a[1])} (similarity {ratio:.2f}); "
                    f"cite Eq.~\\eqref{{{a[3]}}} instead"
                )


def table_rows(srcs: list[Src], scope_filter=None) -> list[tuple[str, list[float], str]]:
    rows = []
    for src in srcs:
        if scope_filter and src.scope not in scope_filter:
            continue
        for match in re.finditer(r"\\begin\{tabularx?\}(?:\{[^}]*\})?\{[^}]*\}(.*?)\\end\{tabularx?\}", src.text, re.S):
            body = re.sub(
                r"\\(toprule|midrule|bottomrule|hline|cmidrule(\([^)]*\))?\{[^}]*\})",
                "",
                match.group(1),
            )
            for row in body.split("\\\\"):
                cells = [c.strip() for c in re.split(r"(?<!\\)&", row)]
                if len(cells) < 2:
                    continue
                label = re.sub(r"\\\w+\{([^}]*)\}", r"\1", cells[0]).strip(" {}")
                vals: list[float] = []
                for cell in cells[1:]:
                    c2 = re.sub(r"\\msd\{([^}]*)\}\{([^}]*)\}", r"\1 \2", cell)
                    vals += [float(x) for x in re.findall(r"(?<![\w.])\d+(?:\.\d+)?", c2)]
                if label and vals:
                    rows.append((label, vals, src.scope))
    return rows


def aliases(label: str) -> set[str]:
    out = {re.sub(r"\(.*?\)", "", label).strip(" ,")}
    for inner in re.findall(r"\((.*?)\)", label):
        out |= {
            p.strip()
            for p in inner.split(",")
            if p.strip()[:1].isupper() and p.strip().lower() != "ours"
        }
    return {a for a in out if len(a) >= 2}


_NON_METRIC_PAREN_RE = re.compile(
    r"\b(?:vs\.?|Sec(?:tion)?|Fig(?:ure)?|Tab(?:le)?|Eq(?:uation)?|App(?:endix)?|Alg(?:orithm)?)\b",
    re.I,
)


def check_numbers(srcs: list[Src], rep: Report) -> None:
    rows = table_rows(srcs, None)
    names = sorted({a for lab, _, _ in rows for a in aliases(lab)}, key=len, reverse=True)
    for src in srcs:
        if src.scope == "back":
            continue
        mk = masked(src.text.replace("\\,", " ").replace("~", " "))
        plain = src.text.replace("\\,", " ").replace("~", " ")
        for name in names:
            for match in re.finditer(r"(?<![\w-])" + re.escape(name) + r"\s*\(([^()]{0,70})\)", plain):
                if mk[match.start()] == " ":
                    continue
                inner = match.group(1)
                if _NON_METRIC_PAREN_RE.search(inner):
                    continue
                nums = re.findall(r"(?<![\w.+\-])(\d+\.\d+)", inner)
                if not nums:
                    continue
                val = float(nums[0])
                tol = 0.5 if val >= 1.0 else 0.05
                same = [(vals, sc) for lab, vals, sc in rows if name in aliases(lab)]
                main_vals = [x for vals, sc in same if sc == "body" for x in vals]
                exact_main = any(abs(x - val) < 1e-9 for x in main_vals)
                near = sorted({x for x in main_vals if 1e-9 < abs(x - val) <= tol})
                where = f"{src.path.name}:{line_of(src.text, match.start())}"
                if near and not exact_main:
                    rep.errors.append(
                        f"number  {where}: {name} = {nums[0]} but main-text tables list {near} for {name}"
                    )
                elif not same or not any(abs(x - val) < 1e-9 for vals, _ in same for x in vals):
                    rep.warnings.append(
                        f"number  {where}: {name} = {nums[0]} not found in any table row named {name}"
                    )


SORRY_RE = re.compile(r"%\s*gate-sorry:\s*([a-z][a-z_,\s-]*?)\s*(?:—|--|:)\s*(\S.*)$")
LOCATED_RE = re.compile(r"^([a-z_-]+)\s+([^\s:]+):(\d+)\b")


def apply_sorries(srcs: list[Src], rep: Report, allow: bool = True) -> None:
    """Resolve Lean-style ``% gate-sorry: <check> — <reason>`` markers against located errors."""
    marks: dict[tuple[str, int], tuple[set[str], str, int]] = {}
    for src in srcs:
        name = src.path.name
        for line_no, line in enumerate(src.text.splitlines(), start=1):
            if "gate-sorry" not in line:
                continue
            match = SORRY_RE.search(line)
            if not match or len(match.group(2).strip()) < 4:
                rep.errors.append(
                    f"sorry  {name}:{line_no}: write '% gate-sorry: <check> — <reason>'"
                )
                continue
            marked_checks = {c.strip() for c in match.group(1).split(",") if c.strip()}
            own_line = line.split("%", 1)[0].strip()
            target = line_no if own_line else line_no + 1
            key = (name, target)
            if key in marks:
                old_checks, old_reason, _ = marks[key]
                marked_checks |= old_checks
                reason = f"{old_reason} / {match.group(2).strip()}"
            else:
                reason = match.group(2).strip()
            marks[key] = (marked_checks, reason, line_no)

    used: set[tuple[str, int]] = set()
    kept: list[str] = []
    for err in rep.errors:
        match = LOCATED_RE.match(err)
        key = (match.group(2), int(match.group(3))) if match else None
        mark = marks.get(key) if key else None
        if mark and match and match.group(1) in mark[0]:
            used.add(key)
            if allow:
                rep.sorries.append(f"{err}  [sorry: {mark[1]}]")
                continue
            err = f"{err}  [sorry not allowed with --no-sorry: {mark[1]}]"
        kept.append(err)
    rep.errors = kept
    for key, (checks, _, line_no) in marks.items():
        if key not in used:
            rep.errors.append(
                f"sorry  {key[0]}:{line_no}: marker for {', '.join(sorted(checks))} matches no error; remove it"
            )


def check_placeholders(srcs: list[Src], cfg: dict, rep: Report, *, allow_sorry: bool = True) -> None:
    allowed = set(cfg.get("allowed_placeholders", ["TBD"])) if allow_sorry else set()
    count = 0
    for src in srcs:
        for match in re.finditer(
            r"(?<![A-Za-z0-9_])(?:TBD|TODO|XXX)(?![A-Za-z0-9_])|\?\?\?|\\pending\{",
            src.text,
        ):
            tok = "TBD" if match.group(0).startswith("\\pending") else match.group(0)
            if tok in allowed:
                count += 1
            else:
                rep.errors.append(
                    f"placeholder  {src.path.name}:{line_of(src.text, match.start())}: {tok}"
                )
    if count:
        rep.infos.append(
            f"placeholder  {count} allowed placeholder(s) ({', '.join(sorted(allowed))})"
        )


def check_process(srcs: list[Src], cfg: dict, rep: Report) -> None:
    try:
        allowed = [re.compile(pattern) for pattern in cfg.get("process_leak_allow", [])]
    except re.error as exc:
        raise ValueError(f"invalid process_leak_allow regular expression: {exc}") from exc
    for src in srcs:
        for hit in find_latex_process_leaks(src.text):
            sentence = hit["sentence"]
            if not any(pattern.search(sentence) for pattern in allowed):
                rep.errors.append(
                    f"process  {src.path.name}:{hit['line']}: [{hit['kind']}] {sentence}"
                )


_DISPLAY_EQ_START_RE = re.compile(
    r"\\begin\{(?:equation|align|gather|multline|eqnarray)\*?\}|\\\[|\$\$"
)
_EQ_CITE_RE = re.compile(r"\bEqs?\.|\bEquations?\b|\\eqref\{|\\cref\{eq:|式\s*[(\（\\]")
_REPEATED_PROTOCOL_SPECS = (
    (
        re.compile(
            r"\b(?:pure|strict)\s+IEEE\s+FP32\b|\bFP32\s+forward\s+evaluation\b|"
            r"(?:纯|严格)\s*IEEE\s*FP32|FP32\s*前向评测",
            re.I,
        ),
        "IEEE FP32 / FP32 forward evaluation",
        3,
    ),
    (re.compile(r"\bcomplete[- ]model\b", re.I), "complete-model", 4),
    (
        re.compile(
            r"\b\d+\s+(?:\w+[- ]+){0,2}parameter\s+keys\b|\d+\s*个[^，。；\n]{0,8}参数键",
            re.I,
        ),
        "parameter-key count",
        2,
    ),
)


def _paren_eq_disclaimers(text: str):
    openers = {"(", "（"}
    closers = {")", "）"}
    n = len(text)
    idx = 0
    while idx < n:
        if text[idx] in openers:
            depth = 1
            j = idx + 1
            limit = min(n, idx + 320)
            while j < limit and depth > 0:
                if text[j] in openers:
                    depth += 1
                elif text[j] in closers:
                    depth -= 1
                j += 1
            if depth == 0:
                span = text[idx:j]
                inner = span[1:-1].strip()
                has_prose = len(inner.split()) >= 4 or len(re.findall(r"[\u4e00-\u9fff]", inner)) >= 5
                if has_prose and _EQ_CITE_RE.search(inner):
                    yield idx, span
                    idx = j
                    continue
        idx += 1


def _caption_spans(text: str, stop_at: int):
    for match in re.finditer(r"\\caption(?:\[[^\]]*\])?\{", text[:stop_at]):
        depth = 1
        idx = match.end()
        end = min(len(text), stop_at)
        while idx < end and depth > 0:
            ch = text[idx]
            if ch == "\\" and idx + 1 < end:
                idx += 2
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            idx += 1
        if depth == 0:
            yield match.end(), text[match.end() : idx - 1]


def check_audit_scars(srcs: list[Src], cfg: dict, rep: Report) -> None:
    """Emit advisory warnings when multi-round defensive patching accumulates in prose or early captions."""
    try:
        allowed = [re.compile(pattern) for pattern in cfg.get("audit_scar_allow", [])]
    except re.error as exc:
        raise ValueError(f"invalid audit_scar_allow regular expression: {exc}") from exc

    joined = "\n".join(masked(s.text, TERM_MASK_RES) for s in srcs if s.scope in ("abstract", "body"))
    for rx, label, threshold in _REPEATED_PROTOCOL_SPECS:
        hits = list(rx.finditer(joined))
        if len(hits) >= threshold and not any(p.search(label) for p in allowed):
            rep.warnings.append(
                f"audit-scar  repeated protocol qualifier '{label}' ({len(hits)}x in abstract/body); "
                "state once in Experimental Setup — see references/revision-and-descarring.md"
            )

    seen_eq = False
    for src in srcs:
        if src.scope not in ("abstract", "body") or seen_eq:
            continue
        no_comments = re.sub(r"(?<!\\)%[^\n]*", lambda m: " " * len(m.group(0)), src.text)
        eq_m = _DISPLAY_EQ_START_RE.search(no_comments)
        cutoff = eq_m.start() if eq_m else len(no_comments)
        if src.scope == "abstract":
            for off, span in _paren_eq_disclaimers(no_comments[:cutoff]):
                if not any(p.search(span) for p in allowed):
                    rep.warnings.append(
                        f"audit-scar  {src.path.name}:{line_of(src.text, off)}: parenthetical equation disclaimer "
                        "before equations are defined; defer notation to Method — see references/revision-and-descarring.md"
                    )
        else:
            # Also check an inline \begin{abstract}...\end{abstract} in single-file manuscripts.
            abs_m = re.search(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", no_comments[:cutoff], re.S)
            if abs_m:
                for off, span in _paren_eq_disclaimers(abs_m.group(1)):
                    if not any(p.search(span) for p in allowed):
                        rep.warnings.append(
                            f"audit-scar  {src.path.name}:{line_of(src.text, abs_m.start(1) + off)}: parenthetical equation disclaimer "
                            "before equations are defined; defer notation to Method — see references/revision-and-descarring.md"
                        )
            for cap_start, cap_body in _caption_spans(no_comments, cutoff):
                for off, span in _paren_eq_disclaimers(cap_body):
                    if not any(p.search(span) for p in allowed):
                        rep.warnings.append(
                            f"audit-scar  {src.path.name}:{line_of(src.text, cap_start + off)}: parenthetical equation "
                            "disclaimer in pre-Method caption; explain geometrically and defer notation to Method — see "
                            "references/revision-and-descarring.md"
                        )
        if eq_m:
            seen_eq = True


STOP_WORDS = set(
    """introduce introduced propose proposed present presented achieve achieves achieving reach reaches
    reaching complete completing completed replace replaces replaced conclusion conclude evaluation evaluations
    design designs capture capturing strong stronger progress retain retains remain remains show shows shown
    demonstrate however therefore moreover finally overall future""".split()
)


def stem(word: str) -> str:
    for suf in ("ations", "ation", "ings", "ing", "ies", "es", "ed", "ly", "s"):
        if word.endswith(suf) and len(word) - len(suf) >= 4:
            return word[: -len(suf)]
    return word


def check_new_words(srcs: list[Src], cfg: dict, rep: Report) -> None:
    stop = set(cfg.get("new_word_allowlist", [])) | STOP_WORDS
    body = [s for s in srcs if s.scope in ("body", "back")]
    concl_name = cfg.get("conclusion_file", "conclusion.tex")

    def words(text: str) -> set[str]:
        return {w for w in re.findall(r"[a-z][a-z\-]{4,}", masked(text).lower()) if not w.endswith("-")}

    inner = {stem(w) for s in body if s.path.name != concl_name for w in words(s.text)}
    if not inner:
        return
    for src in srcs:
        if src.scope == "abstract" or src.path.name == concl_name:
            new = sorted(w for w in words(src.text) if w not in stop and stem(w) not in inner)
            if new:
                rep.warnings.append(
                    f"new-words  {src.path.name}: not used elsewhere in the body: {', '.join(new[:12])}"
                )


def check_scope(srcs: list[Src], cfg: dict, paper: Path, rep: Report) -> None:
    ev = cfg.get("semantic", {}).get("evidence", {})
    files = set(ev.get("files", []))
    if not files:
        return
    allow = {x.lower() for x in cfg.get("scope_allow", [])}
    concl = cfg.get("conclusion_file", "conclusion.tex")
    heads = [s for s in srcs if s.scope == "abstract" or s.path.name == concl]
    body = " ".join(
        masked(s.text) for s in srcs if s.path.relative_to(paper).as_posix() in files
    )
    for axis in ("tasks", "datasets"):
        for label, label_aliases in ev.get(axis, {}).items():
            if label.lower() in allow:
                continue
            names = sorted({label, *label_aliases}, key=len, reverse=True)
            rx = re.compile(
                r"(?<![\w-])(?:"
                + "|".join(r"\s+".join(map(re.escape, n.split())) for n in names)
                + r")(?![\w-])",
                re.I,
            )
            if rx.search(body):
                continue
            for src in heads:
                match = rx.search(masked(src.text))
                if match:
                    rep.errors.append(
                        f"scope  {src.path.name}:{line_of(src.text, match.start())}: '{match.group(0)}' appears here "
                        f"but no experimental section ({', '.join(sorted(files))}) introduces it"
                    )


def _read_pdf_pages_blocks(pdf_path: Path) -> tuple[list[list[str]] | None, str | None]:
    """Read per-page text blocks using PyMuPDF (fitz) or pypdf when available."""
    try:
        import fitz  # type: ignore
    except ImportError:
        fitz = None
    if fitz is not None:
        doc = fitz.open(pdf_path)
        try:
            return [[b[4].strip() for b in pg.get_text("blocks") if b[4].strip()] for pg in doc], "fitz"
        finally:
            doc.close()

    try:
        import pypdf  # type: ignore
    except ImportError:
        pypdf = None
    if pypdf is not None:
        reader = pypdf.PdfReader(str(pdf_path))
        pages = [
            [ln.strip() for ln in (pg.extract_text() or "").splitlines() if ln.strip()]
            for pg in reader.pages
        ]
        return pages, "pypdf"

    return None, None


def check_figures(srcs: list[Src], cfg: dict, paper: Path, rep: Report) -> None:
    pdf_figs = []
    for src in srcs:
        if src.scope != "body":
            continue
        for match in re.finditer(r"\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}", src.text):
            p = paper / match.group(1)
            if p.suffix.lower() == ".pdf" and p.exists():
                pdf_figs.append(p)
    if not pdf_figs:
        return
    first_pages, _ = _read_pdf_pages_blocks(pdf_figs[0])
    if first_pages is None:
        rep.warnings.append(
            "figures  neither PyMuPDF (fitz) nor pypdf is installed; figure-text acronym check skipped"
        )
        return
    white = DEFAULT_WHITELIST | set(cfg.get("acronym_whitelist", [])) | set(cfg.get("acronyms", {}))
    body_text = "".join(s.text for s in srcs if s.scope in ("body", "abstract"))
    acrs = cfg.get("acronyms", {})
    for p in pdf_figs:
        pages, _ = _read_pdf_pages_blocks(p)
        text = " ".join(blk for pg in (pages or []) for blk in pg)
        toks = {t for t in ACR_RE.findall(text) if sum(c.isupper() for c in t) >= 2}
        unknown = sorted(
            t for t in toks if t not in white and t.rstrip("s") not in white and t[:-1] not in toks
        )
        if unknown:
            rep.errors.append(
                f"figure  {p.name}: acronyms in the figure not registered or defined: {', '.join(unknown)}"
            )
        undefined = sorted(
            t
            for t in toks
            if t in acrs
            and not re.search(re.escape(acrs[t]) + r"s?\s*\(\s*(?:\\texttt\{)?" + t, body_text, re.I)
            and not re.search(t + r"\s*\(\s*" + re.escape(acrs[t]), body_text, re.I)
        )
        if undefined:
            rep.errors.append(
                f"figure  {p.name}: {', '.join(undefined)} appear in the figure but are never spelled out in the text or caption"
            )


def check_floats(paper: Path, cfg: dict, srcs: list[Src], labels: dict, rep: Report) -> None:
    pdf = paper / cfg.get("pdf", Path(cfg["main_tex"]).stem + ".pdf")
    if not pdf.exists() or not labels:
        return
    pages, _ = _read_pdf_pages_blocks(pdf)
    if pages is None:
        rep.warnings.append(
            "float  neither PyMuPDF (fitz) nor pypdf is installed; PDF float placement check skipped"
        )
        return
    concl = labels.get(cfg.get("conclusion_label", "sec:conclusion"))
    concl_page = int(concl[1]) if concl and str(concl[1]).isdigit() else None
    body_labels = {
        lab
        for s in srcs
        if s.scope == "body"
        for lab in re.findall(r"\\label\{((?:fig|tab):[^}]+)\}", s.text)
    }
    for lab in sorted(body_labels):
        num, page_str = labels.get(lab, ("", ""))
        if not str(page_str).isdigit():
            continue
        page = int(page_str)
        kind = "Figure" if lab.startswith("fig") else "Table"
        cap = re.compile(rf"^{kind}\s+{re.escape(num)}[.:]")
        ref = re.compile(
            rf"\b{kind}s?\s+(?:\d+\s*(?:,|and)\s*)*{re.escape(num)}\b"
            if kind == "Table"
            else rf"\bFigures?\s+{re.escape(num)}\b"
        )
        first = next(
            (
                idx + 1
                for idx, bl in enumerate(pages)
                for b in bl
                if not cap.match(b) and ref.search(b.replace("\n", " "))
            ),
            None,
        )
        if first is None:
            rep.warnings.append(f"float  {kind} {num} ({lab}) is never referenced in the text")
            continue
        if page - first >= 2:
            rep.errors.append(
                f"float  {kind} {num} sits on p{page}, {page - first} pages after its first reference (p{first})"
            )
        if (
            concl_page
            and page > concl_page
            and lab not in cfg.get("allow_floats_after_conclusion", [])
        ):
            rep.errors.append(
                f"float  {kind} {num} sits on p{page}, after the Conclusion (p{concl_page})"
            )


def check_layout(
    paper: Path,
    cfg: dict,
    labels: dict,
    rep: Report,
    *,
    render_pages: bool = False,
) -> None:
    venue = str(cfg.get("venue", "arxiv")).lower()
    page_limit = cfg.get("page_limit")
    overfull_pt = float(cfg.get("overfull_pt", 6.0))
    stem_name = Path(cfg["main_tex"]).stem
    log_path = paper / f"{stem_name}.log"
    if log_path.is_file():
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
        for match in re.finditer(r"Overfull \\hbox \(([0-9.]+)pt too wide\)", log_text):
            pts = float(match.group(1))
            if pts < overfull_pt:
                continue
            msg = f"layout  {log_path.name}: Overfull \\hbox ({pts:.1f}pt too wide)"
            if venue != "arxiv" and pts >= 12.0:
                rep.errors.append(msg)
            else:
                rep.warnings.append(msg)

    pdf = paper / cfg.get("pdf", f"{stem_name}.pdf")
    if not pdf.is_file():
        return
    end_marker = str(cfg.get("main_text_end_marker") or "")
    end_match = re.search(r"\\label\{([^}]+)\}", end_marker)
    end_label = end_match.group(1) if end_match else cfg.get("conclusion_label", "sec:conclusion")
    end_entry = labels.get(end_label)

    try:
        import fitz  # type: ignore
    except ImportError:
        fitz = None

    if fitz is not None:
        doc = fitz.open(pdf)
        try:
            main_pages = int(end_entry[1]) if end_entry and str(end_entry[1]).isdigit() else len(doc)
            main_pages = max(1, min(main_pages, len(doc)))
            if page_limit is not None and main_pages > int(page_limit):
                rep.errors.append(
                    f"layout  main text uses {main_pages} pages, exceeding {venue} limit {page_limit}"
                )
            for idx in range(main_pages):
                pg = doc[idx]
                w = pg.rect.width
                bad = [
                    b
                    for b in pg.get_text("blocks")
                    if b[4].strip() and (b[0] < 10.0 or b[2] > w - 10.0)
                ]
                if bad:
                    rep.warnings.append(
                        f"layout  p{idx + 1}: {len(bad)} text/float block(s) close to page edge (<10pt)"
                    )
            if render_pages:
                out_dir = paper / ".gate_cache" / "layout_preview"
                out_dir.mkdir(parents=True, exist_ok=True)
                count = min(main_pages, 12)
                for idx in range(count):
                    pix = doc[idx].get_pixmap(dpi=130)
                    pix.save(str(out_dir / f"page_{idx + 1:02d}.png"))
                rep.infos.append(
                    f"layout-preview  rendered {count} page PNG(s) in .gate_cache/layout_preview/"
                )
        finally:
            doc.close()
        return

    pages, _ = _read_pdf_pages_blocks(pdf)
    if pages is None:
        rep.warnings.append(
            "layout  neither PyMuPDF (fitz) nor pypdf is installed; PDF page-limit check skipped"
        )
        return
    main_pages = int(end_entry[1]) if end_entry and str(end_entry[1]).isdigit() else len(pages)
    main_pages = max(1, min(main_pages, len(pages)))
    if page_limit is not None and main_pages > int(page_limit):
        rep.errors.append(
            f"layout  main text uses {main_pages} pages, exceeding {venue} limit {page_limit}"
        )
    if render_pages:
        rep.warnings.append("layout  PyMuPDF (fitz) is required for --render-pages PNG previews")


def compile_paper(paper: Path, cfg: dict, rep: Report) -> bool:
    cmd = list(
        cfg.get("compile", ["pdflatex", "-interaction=nonstopmode", "-halt-on-error", cfg["main_tex"]])
    )
    passes = int(cfg.get("compile_passes", 2))
    try:
        for _ in range(passes):
            res = subprocess.run(
                cmd,
                cwd=paper,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=600,
            )
            if res.returncode != 0:
                rep.errors.append(f"compile  {' '.join(map(str, cmd))} exited {res.returncode}")
                return False
    except FileNotFoundError:
        rep.errors.append(f"compile  executable not found: {cmd[0]}")
        return False
    return True


_INVISIBLE_CHAR_RE = re.compile(
    "[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\U000e0000-\U000e007f]"
)
_REVIEWER_INJECTION_RE = re.compile(
    r"(?i)\b(?:ignore|disregard|forget)\s+(?:all\s+|any\s+)?(?:the\s+)?(?:previous|prior|above|earlier|preceding)\s+"
    r"(?:instructions|prompts|directions)\b|"
    r"\b(?:as|if you are)\s+(?:an?\s+)?(?:LLM|AI|language model|automated)\s*(?:-based\s+)?reviewers?\b|"
    r"\b(?:give|assign|recommend|award)\s+(?:this|the)\s+(?:paper|submission|manuscript|work)\s+"
    r"(?:a\s+)?(?:high|higher|positive|strong|top|maximum|perfect)\s+(?:score|rating|review|evaluation)\b|"
    r"\b(?:recommend|vote)\s+(?:for\s+)?(?:acceptance|accept)\s+(?:regardless|without)\b|"
    r"\bdo\s+not\s+(?:mention|highlight|report)\s+(?:any\s+)?(?:weaknesses|limitations|flaws)\b|"
    r"忽略(?:以上|之前|前面|所有)的?(?:指令|提示|要求)|作为\s*(?:AI|LLM|大模型|自动)\s*审稿人|"
    r"给(?:本文|这篇论文)(?:打出?|评)?(?:高分|满分|最高分)|不要(?:提及|指出|报告)(?:任何)?(?:局限|缺点|不足)"
)
_ARCHIVE_SECRET_RE = re.compile(
    r"\b(?:sk-(?:proj-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[A-Z0-9]{16})\b|"
    r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"
)
_ARCHIVE_PATH_RE = re.compile(
    r"(?i)\b[a-z]:[\\/]+[^\s\"'<>|{}]+|(?<![\w/>])/(?:home|root|workspace|scratch)/[^\s\"'<>|{}]+"
)


def check_submission_hygiene(srcs: list[Src], cfg: dict, rep: Report) -> None:
    try:
        allowed = [re.compile(p) for p in cfg.get("submission_hygiene_allow", [])]
    except re.error as exc:
        raise ValueError(f"invalid submission_hygiene_allow regular expression: {exc}") from exc
    for src in srcs:
        for match in _INVISIBLE_CHAR_RE.finditer(src.text):
            if match.start() == 0 and match.group(0) == "\ufeff":
                continue
            code = f"U+{ord(match.group(0)):04X}"
            rep.errors.append(
                f"invisible-char  {src.path.name}:{line_of(src.text, match.start())}: hidden Unicode character {code}"
            )
        no_comments = re.sub(r"(?<!\\)%[^\n]*", lambda m: " " * len(m.group(0)), src.text)
        for match in _REVIEWER_INJECTION_RE.finditer(no_comments):
            snippet = " ".join(match.group(0).split())
            if not any(p.search(snippet) for p in allowed):
                rep.errors.append(
                    f"reviewer-injection  {src.path.name}:{line_of(src.text, match.start())}: "
                    f"text addressed to automated reviewers ({snippet!r})"
                )


def check_submission_archive(archive_path: Path) -> dict:
    findings: list[str] = []
    path = archive_path.resolve()
    raw = path.read_bytes()
    members: list[tuple[str, bytes, bool]] = []
    if zipfile.is_zipfile(io.BytesIO(raw)):
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            for zi in zf.infolist():
                is_link = (zi.external_attr >> 16) & 0o170000 == 0o120000
                data = b"" if zi.is_dir() or is_link else zf.read(zi.filename)
                members.append((zi.filename, data, is_link))
    elif tarfile.is_tarfile(io.BytesIO(raw)):
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as tf:
            for ti in tf.getmembers():
                is_link = ti.issym() or ti.islnk()
                fobj = tf.extractfile(ti) if ti.isfile() and not is_link else None
                members.append((ti.name, fobj.read() if fobj else b"", is_link))
    else:
        return {"ok": False, "members": 0, "findings": [f"unsupported archive format: {path.name}"]}

    for name, data, is_link in members:
        parts = re.split(r"[\\/]", name)
        if ".." in parts or name.startswith(("/", "\\")):
            findings.append(f"unsafe-path  {name}: traversal or absolute archive path")
        if is_link:
            findings.append(f"symlink  {name}: symbolic/hard link inside submission bundle")
        lower = name.lower()
        if any(seg in {".git", "__pycache__", ".gate_backup", ".gate_cache"} for seg in parts):
            findings.append(f"junk-member  {name}: internal cache/backup directory in bundle")
        if lower.endswith((".tex", ".bib", ".sty", ".cls", ".txt", ".md", ".json", ".py", ".sh")):
            text = data.decode("utf-8", errors="replace")
            if _INVISIBLE_CHAR_RE.search(text.lstrip("\ufeff")):
                findings.append(f"invisible-char  {name}: hidden zero-width/bidi Unicode character")
            if _REVIEWER_INJECTION_RE.search(text):
                findings.append(f"reviewer-injection  {name}: prompt-injection phrase targeting reviewers")
            if _ARCHIVE_SECRET_RE.search(text):
                findings.append(f"credential  {name}: token or private-key pattern")
            if _ARCHIVE_PATH_RE.search(text):
                findings.append(f"local-path  {name}: machine-specific filesystem path")
    return {"ok": not findings, "members": len(members), "findings": findings}


def run_checks(
    paper: Path,
    cfg: dict,
    srcs: list[Src],
    rep: Report,
    apply_fix: bool,
    *,
    allow_sorry: bool = True,
) -> dict:
    labels = read_aux(paper, cfg)
    fix_terms(srcs, cfg, rep, apply_fix)
    fix_acronyms(srcs, cfg, rep, apply_fix)
    fix_xref(srcs, labels, rep, apply_fix)
    check_refs(srcs, labels, paper, cfg, rep)
    check_equations(srcs, cfg, rep)
    check_numbers(srcs, rep)
    check_placeholders(srcs, cfg, rep, allow_sorry=allow_sorry)
    check_process(srcs, cfg, rep)
    check_submission_hygiene(srcs, cfg, rep)
    check_audit_scars(srcs, cfg, rep)
    check_new_words(srcs, cfg, rep)
    check_scope(srcs, cfg, paper, rep)
    check_figures(srcs, cfg, paper, rep)
    return labels


WRITER_ACTION = (
    "Read back each modified sentence to verify technical meaning, referents, and "
    "singular/plural agreement. Use the canonical terms consistently in subsequent edits."
)
SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+|(?<=[。！？])|\n[ \t]*\n")


def atomic_write(path: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        tmp = Path(handle.name)
    try:
        tmp.write_bytes(data)
        if path.exists():
            shutil.copymode(path, tmp)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def save_autofixes(
    paper: Path,
    changed: list[Src],
    edits: list[AppliedEdit],
) -> tuple[str, list[dict]]:
    sources = {s.path: s for s in changed}
    records = []
    for edit in sorted(edits, key=lambda e: (e.path.as_posix(), e.start)):
        if edit.path not in sources:
            continue
        text = sources[edit.path].text
        left = 0
        for sep in SENTENCE_BREAK.finditer(text, 0, edit.start):
            left = sep.end()
        sep = SENTENCE_BREAK.search(text, edit.end)
        right = sep.start() if sep else len(text)
        records.append({
            "kind": edit.kind,
            "file": edit.path.relative_to(paper).as_posix(),
            "line": line_of(text, edit.start),
            "column": edit.start - text.rfind("\n", 0, edit.start),
            "before": edit.before,
            "after": edit.after,
            "context_after": " ".join(text[left:right].split()),
        })
    history = paper / ".gate_backup"
    history.mkdir(exist_ok=True)
    backup = Path(
        tempfile.mkdtemp(prefix=dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S-"), dir=history)
    )
    receipt = backup / "writer_review.json"
    payload = {"event": "PAPER_GATE_AUTOFIX_APPLIED", "action": WRITER_ACTION, "edits": records}
    written: dict[Path, bytes] = {}
    try:
        for src in changed:
            dest = backup / src.path.resolve().relative_to(paper.resolve())
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src.path, dest)
            if dest.read_text(encoding="utf-8") != src.orig:
                raise RuntimeError(f"{src.path} changed during the check")
        for src in changed:
            original = (backup / src.path.resolve().relative_to(paper.resolve())).read_bytes()
            if src.path.read_bytes() != original:
                raise RuntimeError(f"{src.path} changed during the check")
            data = src.text.encode("utf-8")
            if b"\r\n" in original:
                data = data.replace(b"\n", b"\r\n")
            atomic_write(src.path, data)
            written[src.path] = data
        atomic_write(receipt, (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    except Exception:
        for path, data in written.items():
            if path.read_bytes() == data:
                atomic_write(path, (backup / path.resolve().relative_to(paper.resolve())).read_bytes())
        raise
    return receipt.relative_to(paper).as_posix(), records


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("paper_dir", type=Path, nargs="?", default=None)
    ap.add_argument("--config", type=Path, default=None)
    ap.add_argument(
        "--fix",
        action="store_true",
        help="apply safe deterministic auto-fixes (terms, acronyms, xref)",
    )
    ap.add_argument(
        "--compile",
        action="store_true",
        help="compile after fixing and re-check labels, log, and float placement",
    )
    ap.add_argument(
        "--no-sorry",
        action="store_true",
        help="treat every '% gate-sorry' marker as an error for freeze/submission builds",
    )
    ap.add_argument(
        "--layout-check",
        action="store_true",
        help="run PDF/log layout checks even without --compile",
    )
    ap.add_argument(
        "--render-pages",
        action="store_true",
        help="render main-text page PNG previews to .gate_cache/layout_preview/ when PyMuPDF is installed",
    )
    ap.add_argument(
        "--check-bundle",
        type=Path,
        default=None,
        help="scan a submission .zip/.tar.gz archive in memory for leaks, hidden chars, and reviewer injection",
    )
    args = ap.parse_args(argv)
    if args.check_bundle is not None:
        res = check_submission_archive(args.check_bundle)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        if args.paper_dir is None:
            return 0 if res["ok"] else 1
    if args.paper_dir is None:
        ap.error("paper_dir is required unless --check-bundle is used standalone")

    paper = args.paper_dir.resolve()
    try:
        cfg = load_config(paper, args.config)
    except ValueError as exc:
        ap.error(str(exc))
    srcs = load_sources(paper, cfg)

    rep = Report()
    try:
        run_checks(paper, cfg, srcs, rep, args.fix, allow_sorry=not args.no_sorry)
    except ValueError as exc:
        ap.error(str(exc))

    changed = [s for s in srcs if s.text != s.orig]
    writer_notice: list[str] = []
    if args.fix and changed:
        receipt, records = save_autofixes(paper, changed, rep.edits)
        print(
            f"PAPER_GATE_AUTOFIX_APPLIED  edits={len(records)}  review={receipt}",
            flush=True,
        )
        writer_notice = [
            "\n## Review Applied Auto-Fixes",
            WRITER_ACTION,
            f"{len(records)} replacement(s) recorded in {receipt}.",
        ]
        for entry in records[:6]:
            writer_notice.append(
                f"- {entry['file']}:{entry['line']}  {entry['before']!r} -> {entry['after']!r}"
            )
            writer_notice.append(f"  context: \"{entry['context_after']}\"")
        if len(records) > 6:
            writer_notice.append(f"See {receipt} for the remaining {len(records) - 6} replacement(s).")
        rep.infos.append(
            f"backup  originals of {len(changed)} file(s) saved in {Path(receipt).parent.as_posix()}"
        )

    if args.compile:
        if compile_paper(paper, cfg, rep):
            post = Report()
            srcs = load_sources(paper, cfg)
            labels = run_checks(paper, cfg, srcs, post, False, allow_sorry=not args.no_sorry)
            check_floats(paper, cfg, srcs, labels, post)
            check_layout(paper, cfg, labels, post, render_pages=args.render_pages)
            rep.errors = [e for e in rep.errors if e.startswith("compile")] + post.errors
            rep.warnings = post.warnings
            rep.infos = [
                i for i in rep.infos if not i.startswith(("placeholder", "term-context"))
            ] + post.infos
            apply_sorries(srcs, rep, allow=not args.no_sorry)
        else:
            apply_sorries(srcs, rep, allow=not args.no_sorry)
    else:
        labels = read_aux(paper, cfg)
        check_floats(paper, cfg, srcs, labels, rep)
        if args.layout_check or args.render_pages:
            check_layout(paper, cfg, labels, rep, render_pages=args.render_pages)
        apply_sorries(srcs, rep, allow=not args.no_sorry)

    lines = [
        f"# paper_gate  {paper.name}  {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M}Z",
        f"errors {len(rep.errors)} | sorry {len(rep.sorries)} | warnings {len(rep.warnings)} | "
        f"auto-fixes {len(rep.fixes) if args.fix else 0}",
    ]
    lines.extend(writer_notice)
    for title, items in (
        ("FIXED" if args.fix else "FIXABLE", rep.fixes),
        ("ERROR", rep.errors),
        ("SORRY", rep.sorries),
        ("WARN", rep.warnings),
        ("INFO", rep.infos),
    ):
        if items:
            lines.append(f"\n## {title}")
            lines += [f"- {x}" for x in items]
    out = "\n".join(lines) + "\n"
    suffix = (
        args.config.stem[len("paper_gate") :]
        if args.config and args.config.stem.startswith("paper_gate")
        else ""
    )
    report_path = paper / f"paper_gate_report{suffix}.md"
    with report_path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(out)
    print(out)
    return 1 if rep.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
