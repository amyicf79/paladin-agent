"""本地文件事实源（LocalFileSource）的回归测试。

锁定「事实源补强」的核心承诺：
  * 零依赖、无需票据：从本地目录检索来源，可直接当 Retriever 注入 research_claim；
  * 数字/日期原子加权排序，命中段优先；
  * 跳过 .git / __pycache__ 等噪声目录；读文件失败不崩；
  * 检索不到来源 = unverified（留白），绝不伪造。
"""
from pathlib import Path

from paladin.verification import ClaimStatus, LocalFileSource, research_claim


def _write(p: Path, text: str):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _docs(tmp_path):
    d = tmp_path / "docs"
    _write(d / "company.md", "# 公司\n\n该公司成立于 1999 年，总部在深圳。\n")
    _write(d / "revenue.md", "# 营收\n\n本季度营收增长 30%。\n")
    # 噪声目录里的矛盾内容必须被跳过
    _write(d / ".git" / "noise.md", "公司成立于 2003 年。\n")
    _write(d / "__pycache__" / "cache.md", "公司成立于 1998 年。\n")
    return d


def test_verified_from_local_files(tmp_path):
    src = LocalFileSource(_docs(tmp_path))
    r = research_claim("公司成立于 1999 年", src, root=tmp_path)
    assert r.status is ClaimStatus.VERIFIED
    assert r.raw["retrieved_count"] >= 1
    assert any("company.md" in e for e in r.evidence)


def test_blocked_when_local_source_contradicts(tmp_path):
    d = tmp_path / "docs"
    _write(d / "c.md", "公司成立于 2003 年。\n")
    r = research_claim("公司成立于 1999 年", LocalFileSource(d), root=tmp_path)
    assert r.status is ClaimStatus.BLOCKED


def test_unverified_when_no_local_match(tmp_path):
    d = tmp_path / "docs"
    _write(d / "c.md", "这是一段完全无关的文字，讲的是天气。\n")
    r = research_claim("公司成立于 1999 年", LocalFileSource(d), root=tmp_path)
    assert r.status is ClaimStatus.UNVERIFIED
    assert r.passed  # 留白不拦截


def test_empty_or_missing_dir_yields_no_sources(tmp_path):
    src = LocalFileSource(tmp_path / "nope")
    assert src.retrieve("成立于 1999 年", 3) == []


def test_number_weighting_prioritizes_matching_number(tmp_path):
    d = tmp_path / "docs"
    # 两段都含「成立于」，但只有一段含数字 1999
    _write(d / "a.md", "该公司成立于很久以前，具体年份不详。\n")
    _write(d / "b.md", "该公司成立于 1999 年。\n")
    src = LocalFileSource(d)
    out = src.retrieve("公司成立于 1999 年", limit=1)
    assert out and "1999" in out[0].text


def test_skips_noise_dirs(tmp_path):
    d = _docs(tmp_path)
    src = LocalFileSource(d)
    texts = [s.text for s in src.retrieve("成立于 1999 年", limit=10)]
    # .git / __pycache__ 里的 2003 / 1998 不得进入结果
    assert all("2003" not in t and "1998" not in t for t in texts)


def test_relative_ref_for_single_dir(tmp_path):
    d = _docs(tmp_path)
    src = LocalFileSource(d)
    out = src.retrieve("成立于 1999 年", limit=1)
    assert out and out[0].ref == "company.md"  # 单目录 → 相对路径


def test_binary_file_does_not_crash(tmp_path):
    d = tmp_path / "docs"
    p = _write(d / "bin.md", "")
    p.write_bytes(b"\x00\x01\x02\xff\xfe binary \x00")
    src = LocalFileSource(d)
    assert src.retrieve("成立于 1999 年", 3) == []  # 不抛异常，留白


def test_multiple_paths_and_custom_extensions(tmp_path):
    d = tmp_path / "docs"
    _write(d / "a.txt", "成立于 1999 年\n")
    _write(d / "b.csv", "成立于 1999 年\n")
    # 默认扩展名不含 .csv；显式指定后即可命中
    src_default = LocalFileSource(d)
    assert all(s.ref == "a.txt" for s in src_default.retrieve("成立于 1999 年", 5))
    src_csv = LocalFileSource(d, extensions=[".txt", ".csv"])
    refs = {s.ref for s in src_csv.retrieve("成立于 1999 年", 5)}
    assert "b.csv" in refs


def test_callable_as_retriever(tmp_path):
    d = _docs(tmp_path)
    src = LocalFileSource(d)
    r = research_claim("营收增长 30%", src, root=tmp_path)
    assert r.status is ClaimStatus.VERIFIED
