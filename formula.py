"""卡片和题目里的公式：$...$ 是行内公式，$$...$$ 单独成段时是独立公式，网页用 KaTeX 显示。

这里管三件事：补救模型在 JSON 里写错的反斜杠，按显示出来的字算长度，检查公式能不能正常显示。
"""
import json
import re

FORMULA = re.compile(r"\$\$[^$]+\$\$|\$[^$]+\$")

# ---- 允许的命令。每一个都在浏览器里用 KaTeX 渲染过 ----

FONTS = "mathrm mathbf mathit mathsf mathbb mathcal text".split()
WRAPPERS = "boldsymbol bm operatorname hat widehat bar tilde widetilde vec overline underline underbrace overbrace".split()
# 命令后面必须跟几个参数
ARGUMENTS = {
    **dict.fromkeys(FONTS + WRAPPERS + ["sqrt"], 1),
    **dict.fromkeys("frac dfrac tfrac binom overset underset".split(), 2),
}
SIZES = "big Big bigg Bigg bigl bigr Bigl Bigr biggl biggr".split()
OPEN_CLOSE = "langle rangle lfloor rfloor lceil rceil lvert rvert lVert rVert vert Vert".split()
OPERATORS = """
sum prod log ln exp max min argmax argmin arg lim sup inf sin cos tan tanh det dim Pr
quad qquad displaystyle textstyle
""".split()
SYMBOLS = OPEN_CLOSE + OPERATORS + """
int cdot times div pm mp ast star circ bullet oplus otimes odot
top infty partial nabla ell prime forall exists neg mid parallel perp
approx neq ne leq le geq ge ll gg equiv sim simeq propto in notin subset subseteq cup cap
to mapsto rightarrow leftarrow leftrightarrow longrightarrow Rightarrow Leftarrow Leftrightarrow uparrow downarrow
ldots cdots vdots ddots dots
alpha beta gamma delta epsilon varepsilon zeta eta theta iota kappa lambda mu nu xi pi rho sigma tau phi varphi chi psi omega
Gamma Delta Theta Lambda Xi Pi Sigma Phi Psi Omega
""".split()
# 不加花括号就不能当上下标或参数的命令。FONTS 可以当上下标，如 x^\mathrm{T}
NEEDS_BRACES = {*WRAPPERS, *SIZES, *OPERATORS, "sqrt", "frac", "dfrac", "tfrac", "binom", "overset", "underset", "left", "begin"}
COMMANDS = {*ARGUMENTS, *SIZES, *SYMBOLS, "left", "right", "begin", "end"}
ENVIRONMENTS = "bmatrix pmatrix matrix Bmatrix vmatrix Vmatrix cases aligned".split()
ESCAPED = r"\{ \} \| \% \_ \, \; \: \!".split() + ["\\ "]
DELIMITERS = {*"()[]|./", r"\{", r"\}", r"\|", *("\\" + name for name in OPEN_CLOSE)}
# 公式里除了 ASCII 只收这几个，KaTeX 认得
UNICODE = "×·÷±−∞≤≥≠≈→∈…"
CJK = re.compile("[　-〿一-鿿＀-￯]")
SCRIPT_CHARS = "√¹²³ᴬ-ᵪ⁰-ₜ"
# 公式外面不该有的写法
LOOSE = re.compile(
    rf"[{SCRIPT_CHARS}]|\\[A-Za-z]*|(?<![A-Za-z0-9_])[A-Za-z]_[A-Za-z0-9{{}}]+|[A-Za-z0-9)]\^[A-Za-z0-9({{+−-]+"
)
NAMES = "|".join(sorted(COMMANDS, key=len, reverse=True))


# ---- 反斜杠补救 ----

ESCAPE = re.compile(r'\\u[0-9a-fA-F]{4}|\\.|"|\$\$|\$', re.S)
LETTERS = re.compile(r"[A-Za-z]+")
# 换行后面正好接上字母也很常见，所以只认这几个命令
NEWLINE_LIKE = {"nabla", "ne", "neq", "neg", "not", "notin", "nu"}


def fix_escapes(raw):
    r"""补上模型在 JSON 字符串里漏写的反斜杠，写对的地方原样不动。

    漏写时有两种后果：\s、\c 这类会让整个 JSON 读不了；\f、\b、\t、\r、\n 会被读成控制字符，
    \frac 就变成了“换页符加 rac”。后一种要看是不是在公式里，才分得清是命令还是真的换行。
    """
    out, done = [], 0
    quoted, inside = False, ""  # inside 是所在公式的开头记号，不在公式里时为空
    for match in ESCAPE.finditer(raw):
        token, start = match[0], match.start()
        if token == '"':
            quoted, inside = not quoted, ""
        elif token[0] == "$":
            # 两个行内公式紧挨着时中间也是 $$，这时仍在公式里
            inside = "$" if (inside, token) == ("$", "$$") else "" if inside else token
        elif quoted and missing_backslash(token, raw, start, inside):
            before = raw[done:start]
            slashes = len(before) - len(before.rstrip("\\"))
            # \\\frac 是矩阵换行紧跟着一个命令，两边都漏写了一层
            row = {2: r"\\ ", 4: " "}.get(slashes, "") if inside else ""
            out += [before, row, "\\"]
            done = start
    return "".join(out) + raw[done:]


def missing_backslash(token, raw, start, inside):
    kind = token[1]
    if kind in '"/\\' or len(token) == 6:
        return False
    if kind not in "bfnrt":
        return True
    name = LETTERS.match(raw, start + 1)[0]
    if len(name) == 1:
        return False
    if kind == "n":
        # 不等号不会出现在公式开头，那里的 \ne 是换行加字母 e
        opening = raw[:start].endswith("$")
        return bool(inside) and name in NEWLINE_LIKE and not (opening and name in ("ne", "neq"))
    return bool(inside) or name in COMMANDS


def restore(text):
    """读出来以后再修一遍：公式里残留的控制字符、少写一层的矩阵换行、多写了一层的反斜杠。"""
    text = re.sub("\x08(?=[A-Za-z])", r"\\b", text)
    text = re.sub("\x0c(?=[A-Za-z])", r"\\f", text)
    out, done = [], 0
    for match in FORMULA.finditer(text):
        out += [restore_plain(text[done : match.start()]), restore_formula(match[0])]
        done = match.end()
    return "".join(out) + restore_plain(text[done:])


def restore_plain(text):
    # 多写了一层的换行会显示成 \n 两个字符
    return re.sub(r"\\n(?!(?:abla|eq?|eg|ot(?:in)?|u)(?![A-Za-z]))", "\n", text)


def restore_formula(text):
    text = re.sub(rf"([\t\r])(?=[A-Za-z])", lambda m: m[0] if not known(m) else {"\t": r"\t", "\r": r"\r"}[m[1]], text)
    if r"\begin" in text:
        return re.sub(r"(?<!\\)\\(?=[\s\d&+-])", r"\\\\", text)
    return re.sub(rf"\\\\(?=(?:{NAMES})(?![A-Za-z]))", r"\\", text)


def known(match):
    letter = {"\t": "t", "\r": "r"}[match[1]]
    return letter + LETTERS.match(match.string, match.end())[0] in COMMANDS


def load_object(text):
    """读模型回复的 JSON 对象，读不了返回 None。"""
    try:
        # 字符串里直接写了换行的也收
        value = json.loads(fix_escapes(text), strict=False)
    except ValueError:
        return None
    return walk(value) if isinstance(value, dict) else None


def walk(value):
    if isinstance(value, dict):
        return {key: walk(item) for key, item in value.items()}
    if isinstance(value, list):
        return [walk(item) for item in value]
    return restore(value) if isinstance(value, str) else value


# ---- 整理和字数 ----


def one_line(text):
    """题干、选项这类只有一段的文字：去掉换行，独立公式改成行内公式。"""
    return " ".join(FORMULA.sub(lambda match: f"${match[0].strip('$')}$", text).split())


def paragraphs(text):
    """卡片正文：段与段之间统一空一行，独立公式自成一段，公式内部不换行。"""
    out, done = [], 0
    display = False
    for match in FORMULA.finditer(text):
        out.append(after(text[done : match.start()], display))
        display = match[0].startswith("$$")
        source = " ".join(match[0].split())
        out.append(f"\n\n{source}\n\n" if display else source)
        done = match.end()
    out.append(after(text[done:], display))
    # 网页按空行分段，单个换行不起作用，统一成空行
    return re.sub(r"\s*\n\s*", "\n\n", "".join(out)).strip()


def after(text, display):
    # 独立公式自成一段以后，跟在它后面的标点会单独留在下一段开头
    return re.sub(r"^\s*[，。；：、,.;:]+", "", text) if display else text


def visible_length(text):
    """显示出来有多少字。公式里一个命令算 1 个字，$、花括号、^、_、反斜杠、& 和空格不算。"""
    return len(FORMULA.sub(lambda match: visible(match[0]), text))


VISIBLE = re.compile(r"\\\\|\\(?:begin|end)\{[^}]*\}|\\[A-Za-z]+|\\.|[\s{}^_&$\\]", re.S)


def visible(formula):
    return VISIBLE.sub(lambda m: "#" if re.match(r"\\[A-Za-z{}|%_]", m[0]) else "", formula)


# ---- 检查 ----


class Broken(Exception):
    """公式有问题，内容接在公式后面读。"""


def formula_problems(text):
    """公式写得不对、或者该写成公式却没写的地方。没有问题时返回空列表。"""
    rest = FORMULA.sub(" ", text)
    if "$" in rest:
        return ["$ 没有成对，或者有空的公式。"]
    problems = []
    for formula in dict.fromkeys(FORMULA.findall(text)):
        try:
            Reader(formula.strip("$")).check()
        except Broken as error:
            problems.append(f"公式 {formula} {error}。")
    if match := LOOSE.search(rest):
        problems.append(f"“{match[0]}”要写成 LaTeX，放进 $...$ 里。")
    return problems


class Reader:
    """按 KaTeX 的规则把公式读一遍，读不通就抛 Broken。只认允许清单里的命令。"""

    def __init__(self, source):
        self.source = source
        self.tokens = re.findall(r"\\[A-Za-z]+|\\.|\S", source, re.S)
        self.at = 0

    def check(self):
        if re.search(rf"\\\\(?:\[|(?:{NAMES})(?![A-Za-z]))", self.source):
            raise Broken(r"里的 \\ 后面要空一格；如果是命令，反斜杠多写了一个")
        self.run(())

    def peek(self):
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def take(self):
        token = self.peek()
        self.at += 1
        return token

    def expect(self, wanted, problem):
        if self.take() != wanted:
            raise Broken(problem)

    def run(self, closers, table=False):
        r"""读到 closers 之一或者结尾为止。table 表示在矩阵里，可以用 & 和 \\。"""
        scripts = set()  # 当前符号已经有了哪几个上下标
        while (token := self.peek()) is not None and token not in closers:
            self.take()
            if token in "^_":
                if token in scripts:
                    raise Broken(f"里同一个符号连着写了两个 {token}，要用花括号分组")
                scripts.add(token)
                self.argument(token)
            elif token == "'":
                # 撇号也是上标：x'^2 可以，x^2' 不行
                if "^" in scripts:
                    raise Broken("里的撇号要写在 ^ 前面")
            else:
                scripts.clear()
                self.atom(token, table)

    def group(self):
        self.run(("}",))
        self.expect("}", "的花括号没有配对")

    def atom(self, token, table=False):
        name = token[1:] if token[0] == "\\" else ""
        if token == "{":
            self.group()
        elif token == "}":
            raise Broken("的花括号没有配对")
        elif token in ("&", r"\\"):
            if not table:
                raise Broken(r"里的 & 和 \\ 只能用在矩阵里")
        elif name == "left":
            self.delimiter(token)
            self.run((r"\right",))
            self.expect(r"\right", r"里的 \left 和 \right 没有成对")
            self.delimiter(r"\right")
        elif name == "right":
            raise Broken(r"里的 \left 和 \right 没有成对")
        elif name == "begin":
            environment = self.environment()
            if environment not in ENVIRONMENTS:
                raise Broken(f"里的环境 {environment} 不能用，可以用 {'、'.join(ENVIRONMENTS)}")
            self.run((r"\end",), table=True)
            self.expect(r"\end", r"里的 \begin 和 \end 没有配对")
            if self.environment() != environment:
                raise Broken(r"里的 \begin 和 \end 没有配对")
        elif name == "end":
            raise Broken(r"里的 \begin 和 \end 没有配对")
        elif name in SIZES:
            self.delimiter(token)
        elif name in ARGUMENTS:
            if name == "sqrt" and self.peek() == "[":
                self.run(("]",))
                self.expect("]", r"里 \sqrt 的方括号没有配对")
            for _ in range(ARGUMENTS[name]):
                self.argument(token, name == "text")
        elif name in SYMBOLS or token in ESCAPED:
            pass
        elif name and name.isalpha():
            raise Broken(f"里的 {token} 不在可以用的命令里；函数名写成 \\mathrm{{{name}}}")
        elif name or token in "\\%#":
            raise Broken(f"里的 {token} 不能用")
        elif CJK.match(token):
            raise Broken("里有汉字或中文标点，要移到公式外面")
        elif not token.isascii() and token not in UNICODE:
            raise Broken(f"里的 {token} 要改用 LaTeX 命令")

    def argument(self, owner, plain=False):
        token = self.take()
        if token is None or token in ("}", "&", r"\\", "^", "_", "'", r"\right", r"\end"):
            raise Broken(f"里的 {owner} 后面少了内容")
        name = token[1:]
        if plain:
            if token != "{":
                raise Broken(f"里的 {owner} 后面要用花括号")
            while (token := self.take()) != "}":
                if token is None or token in "^_&{%#" or token[0] == "\\" or CJK.match(token):
                    raise Broken(r"里的 \text 只能放英文字母和数字")
        elif token == "{":
            self.group()
        elif name in NEEDS_BRACES or name in FONTS and owner not in "^_":
            raise Broken(f"里 {owner} 后面的 {token} 要用花括号括起来")
        else:
            self.atom(token)

    def delimiter(self, owner):
        if self.take() not in DELIMITERS:
            raise Broken(f"里的 {owner} 后面要跟括号")

    def environment(self):
        self.expect("{", r"里的 \begin 和 \end 后面要写环境名")
        name = ""
        while (token := self.take()) not in ("}", None):
            name += token
        return name
