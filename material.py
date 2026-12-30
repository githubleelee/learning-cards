"""读资料：全部在本机完成，不联网。"""
import io
import re

MAX_PAGES = 100
PAGE_CHARS = 1500  # txt、md 没有页，按这个字数切


class Unreadable(Exception):
    """资料读不了，内容是给用户看的说明。"""


def parse_pages(text):
    """把 2-15,49-57 变成页码集合，留空返回 None。"""
    text = re.sub(r"\s", "", text).replace("，", ",").replace("、", ",")
    if not text:
        return None
    pages = set()
    for part in text.split(","):
        found = re.fullmatch(r"(\d{1,5})(?:-(\d{1,5}))?", part)
        first, last = (int(found[1]), int(found[2] or found[1])) if found else (0, 0)
        if not 1 <= first <= last:
            raise Unreadable(f"页码“{part[:20]}”看不懂。写法如 2-15,49-57，页码从 1 开始；留空就是全部。")
        pages.update(range(first, last + 1))
    return pages


def format_pages(pages):
    """parse_pages 反过来：[2, 3, 4, 9] 变成 2-4,9。"""
    ranges = []
    for page in pages:
        if ranges and page == ranges[-1][1] + 1:
            ranges[-1][1] = page
        else:
            ranges.append([page, page])
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in ranges)


def pdf_reader(raw):
    try:
        import pypdf
    except ImportError:
        raise Unreadable("读取 PDF 需要先安装：python -m pip install pypdf") from None
    try:
        reader = pypdf.PdfReader(io.BytesIO(raw))
        return len(reader.pages), lambda page: reader.pages[page - 1].extract_text()
    except Exception:
        raise Unreadable("打不开这份 PDF，可能是文件损坏或者加了密码。") from None


def split_text(raw):
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            pass
    else:
        raise Unreadable("认不出这份文本的编码，请另存为 UTF-8 再试。")
    pages = [""]
    for line in text.splitlines(keepends=True):
        for start in range(0, len(line), PAGE_CHARS):
            piece = line[start : start + PAGE_CHARS]
            if pages[-1] and len(pages[-1]) + len(piece) > PAGE_CHARS:
                pages.append("")
            pages[-1] += piece
    return len(pages), lambda page: pages[page - 1]


def read(name, raw, pages_text=""):
    """只取选中的页。返回资料名、总页数、选中的页、没有文字的页、总字数和各页文字。"""
    name = re.split(r"[\\/]", name)[-1]
    wanted = parse_pages(pages_text)
    kind = name.lower().rpartition(".")[2]
    if kind not in ("pdf", "txt", "md"):
        raise Unreadable("只能读 PDF、txt 和 md 文件。")
    total, text_of = pdf_reader(raw) if kind == "pdf" else split_text(raw)
    selected = sorted(wanted or range(1, total + 1))
    if selected and selected[-1] > total:
        raise Unreadable(f"这份资料只有 {total} 页，选不了第 {selected[-1]} 页。")
    if len(selected) > MAX_PAGES:
        raise Unreadable(f"选中了 {len(selected)} 页，一次最多 {MAX_PAGES} 页。请填写页码范围。")
    texts = {}
    for page in selected:
        try:
            # 有的 PDF 会抽出不成对的代理字符，存盘时会报错
            texts[page] = text_of(page).encode("utf-8", "ignore").decode("utf-8").strip()
        except Exception:
            raise Unreadable(f"第 {page} 页读不出来，请在页码范围里去掉它再试。") from None
    if not any(texts.values()):
        raise Unreadable("选中的页里没有可提取的文字，可能是扫描版。请换一份带文字的资料。")
    return {
        "name": name,
        "total": total,
        "selected": selected,
        "empty": [page for page in selected if not texts[page]],
        "chars": sum(map(len, texts.values())),
        "texts": [{"page": page, "text": text} for page, text in texts.items() if text],
    }
