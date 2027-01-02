"""Sections and plain-English notes for languages other than Python.

This does not parse each language. It reads the shape that conventionally
formatted code has (indentation and leading keywords), which covers
JavaScript, TypeScript, Java, C, C++, Go, Rust, Ruby and PHP alike.
"""
import re

CONTROL = re.compile(r"^(?:\}\s*)?(if|else\s+if|elseif|elsif|elif|unless|for|foreach|while|until|switch|"
                     r"match|select|try|catch|rescue|finally|else|loop|do|begin)\b")
CLOSER = re.compile(r"^(?:[}\])]|end\b|end(?:if|for|foreach|while|switch)\b|else\b|elseif\b|elsif\b|catch\b|rescue\b|finally\b|ensure\b|when\b)")
DEFINES = re.compile(r"^(?:(?:pub|export|default|async|static|public|private|protected|final|"
                     r"abstract|inline|virtual|extern|unsafe|readonly)\s+)*"
                     r"(def|fn|func|function|class|struct|enum|interface|impl|module|trait|type)\b"
                     r"\s*(?:\([^)]*\)\s*)?([A-Za-z_][\w:.]*)?")
DECLARED = re.compile(r"(?:^|\s|\*|&)([A-Za-z_$@][\w$.\->\[\]]*(?:\s*,\s*[A-Za-z_$@]\w*)*)$")
ASSIGN = re.compile(r"(?<![=!<>+\-*/%&|^:])(?::=|=(?![=>~]))")
AUGMENT = re.compile(r"^(.+?)\s*(\+=|-=|\*=|/=|%=|\*\*=|\.=|\?\?=|\|\|=|&&=|<<=|>>=|\|=|&=|\^=)\s*(.+)$")
CALL = re.compile(r"^(?:await\s+)?(?:new\s+)?[A-Za-z_$@\\][\w$.:\->!?\[\]<>\\]*\s*(\(|!\s*[\(\[])")


def short(text, limit=56):
    text = " ".join(text.split()).replace("`", "'")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def indent(line):
    wide = line.expandtabs(4)
    return len(wide) - len(wide.lstrip())


def strip_comments(lines, language):
    """Return (code without comments, comment text) for every line."""
    ruby, rust, php = language == "rb", language == "rs", language == "php"
    csharp = language == "cs"
    code, comments = [], []
    block = False
    raw = False                     # inside a C# """ string
    quote = None
    for line in lines:
        out, note, i = [], [], 0
        if quote != "`":
            quote = None            # only template and raw strings span lines
        while i < len(line):
            char = line[i]
            if block:
                end = line.find("*/", i)
                note.append(line[i:] if end < 0 else line[i:end])
                if end < 0:
                    break
                i, block = end + 2, False
                continue
            if raw:
                end = line.find('"""', i)
                if end < 0:
                    break
                out.append('"""')
                i, raw = end + 3, False
                continue
            if quote:
                out.append(line[i:i + 2] if char == "\\" else char)
                if char == quote:
                    quote = None
                i += 2 if char == "\\" else 1
                continue
            if csharp and line.startswith('"""', i):
                end = line.find('"""', i + 3)
                if end < 0:
                    out.append('"""')
                    raw = True
                    break
                out.append(line[i:end + 3])
                i = end + 3
                continue
            if char in "\"`" or (char == "'" and (not rust or re.match(r"'(\\.|[^\\])'", line[i:]))):
                quote = char
            elif (ruby and char == "#") or (php and char == "#" and not line.startswith("#[", i)):
                note.append(line[i + 1:])
                break
            elif not ruby and line.startswith("//", i):
                note.append(line[i + 2:])
                break
            elif not ruby and line.startswith("/*", i):
                block, i = True, i + 2
                continue
            out.append(char)
            i += 1
        text = "".join(out)
        if php:
            text = re.sub(r"<\?php\b|\?>", "", text)
        code.append(text.rstrip())
        comments.append(" ".join(note).strip(" -=*/#!"))
    return code, comments


def condition(text, keyword):
    rest = text[text.index(keyword) + len(keyword):].strip()
    rest = re.sub(r"\s*(\{|then|do|:)\s*$", "", rest).strip()
    if rest.startswith("("):
        depth = 0
        for i, char in enumerate(rest):
            depth += {"(": 1, ")": -1}.get(char, 0)
            if depth == 0:
                return rest[1:i]
    return rest


PRINTS = re.compile(r"^(console\.\w+|print|puts|printf|println!|eprintln!|System\.(out|err)\.print\w*|"
                    r"fmt\.Print\w*|Console\.(Error\.)?Write(Line)?)\b|^(std::)?(cout|cerr|clog)\s*<<")


def idiom(s):
    """Lines whose meaning is a habit of one language."""
    found = re.match(r"^(?:require|include)(?:_once)?\b\s*\(?(.+?)\)?$", s)
    if found and ("$" in s or "'" in s or '"' in s):
        return "call", f"Loads `{short(found.group(1))}`"
    found = re.match(r"^unset\s*\((.+)\)$", s)
    if found:
        return "other", f"Removes `{short(found.group(1))}`"
    found = re.match(r"^echo\b\s*(.+)$", s)
    if found:
        return "call", f"Outputs `{short(found.group(1))}`"
    found = re.match(r"^(\$[\w\->:$\[\]'\"]*?)\[\]\s*=(?![=>])\s*(.+)$", s)
    if found:
        return "assign", f"Appends `{short(found.group(2))}` to `{found.group(1)}`"
    if PRINTS.match(s):
        return "call", "Prints to the console"
    found = re.match(r"^defer\s+(.+)$", s)
    if found:
        what = "a function" if found.group(1).startswith("func") else f"`{short(found.group(1))}`"
        return "other", f"Schedules {what} to run when this function ends"
    found = re.match(r"^go\s+(.+)$", s)
    if found:
        what = "a function" if found.group(1).startswith("func") else f"`{short(found.group(1))}`"
        return "call", f"Starts {what} running alongside"
    found = re.match(r"^([\w.\[\]]+)\s*<-\s*(.+)$", s)
    if found:
        return "other", f"Sends `{short(found.group(2))}` to the channel `{found.group(1)}`"
    found = re.match(r"^var\s+(\w+)\s+[\w.*\[\]]+$", s)
    if found:
        return "declare", f"Declares `{found.group(1)}`"
    found = re.match(r"^synchronized\s*\((.*)\)\s*\{?$", s)
    if found:
        return "other", f"Takes the lock on `{short(found.group(1))}`"
    found = re.match(r"^([@$]?[A-Za-z_][\w.]*)\s*<<(?!=)\s*(.+)$", s)
    if found:
        return "assign", f"Appends `{short(found.group(2))}` to `{found.group(1)}`"
    if re.search(r"\bdo(\s*\|[^|]*\|)?$", s) and not re.search(r"\.(each|each_with_index|map|select|times)\b", s):
        called = re.sub(r"\s*do(\s*[|][^|]*[|])?$", "", s)
        return "call", f"Calls `{short(called)}` with a block"
    # C++ braces: std::map<K, V> stock{...}
    found = re.match(r"^(?:const\s+)?[A-Za-z_][\w:]*(?:<.*>)?[\s*&]+([A-Za-z_]\w*)\s*(\{.*\})$", s)
    if found and found.group(2) != "{":
        return "assign", f"Stores `{short(found.group(2))}` in `{found.group(1)}`"
    if s.startswith("."):
        return "other", f"Continues the chain: `{short(s)}`"
    found = re.match(r"^(?:case|when)\s+(.+?):?$", s)
    if found:
        return "other", f"The case for `{short(found.group(1))}`"
    if re.match(r"^[a-z_]\w*$", s) and s not in ("break", "continue", "next", "pass", "end"):
        return "other", f"Uses `{s}` as the result"
    return None


CS_WORDS = (r"(?:public|private|protected|internal|static|virtual|override|abstract|sealed|async|"
            r"extern|unsafe|new|partial|readonly|required|file|ref)")
CS_TYPE = r"(?:\([^()]*\)|[A-Za-z_][\w.]*(?:<.*>)?)[\[\],?]*"      # int, List<T>, (int, int)
CS_KINDS = re.compile(rf"^(?:{CS_WORDS}\s+)*(class|struct|interface|enum|record(?:\s+(?:class|struct))?|"
                      r"delegate|event)\s+(.+)$")
# A method needs either a word like `public` or a type in front of its name.
CS_METHOD = re.compile(rf"^(?!(?:await|return|new|throw|else|yield|case|goto|when)\b)"
                       rf"(?:(?:{CS_WORDS}\s+)+(?:{CS_TYPE}\s+)?|{CS_TYPE}\s+)"
                       r"([A-Za-z_]\w*)\s*(?:<[\w\s,]*>)?\s*\((?:[^;]*)$|"
                       rf"^(?!(?:await|return|new|throw|else|yield|case|goto|when)\b)(?:{CS_WORDS}\s+)*{CS_TYPE}\s+"
                       r"([A-Za-z_]\w*)\s*(?:<[\w\s,]*>)?\s*\([^=]*\)\s*=>.*$")
CS_PROPERTY = re.compile(rf"^(?:{CS_WORDS}\s+)+{CS_TYPE}\s+([A-Za-z_]\w*)\s*(?:\{{\s*(?:get|set|init)\b.*|=>.*)$")


def csharp(s):
    """Lines that mean something of their own in C#."""
    found = re.match(r"^(?:global\s+)?using\s+(?:static\s+)?([\w.]+)$|^(?:global\s+)?using\s+\w+\s*=\s*([\w.<>]+)$", s)
    if found:
        return "other", f"Uses the names in `{found.group(1) or found.group(2)}`"
    found = re.match(r"^namespace\s+([\w.]+)", s)
    if found:
        return "other", f"Puts what follows in the namespace `{found.group(1)}`"
    found = re.match(r"^\[(.+)\]$", s)
    if found and re.match(r"^[A-Z]\w*(\(|\]|,|$)", found.group(1)):
        return "other", f"Marks what follows with `{short(found.group(1))}`"
    found = CS_KINDS.match(s)
    if found:
        kind, rest = found.groups()
        if kind in ("delegate", "event"):
            words = re.split(r"[({=;]", rest)[0].split()
            return "other", f"Declares the {kind} `{short(words[-1] if words else rest)}`"
        name = re.match(r"[\w]+(?:<[\w\s,]*>)?", rest)
        return "def", f"Defines the {kind.split()[0]} `{name.group(0) if name else short(rest)}`"
    found = re.match(r"^(?:await\s+)?using\s*\((.+)\)\s*\{?$", s)
    if found:
        return "other", f"Uses `{short(found.group(1))}`, and closes it after the block"
    found = re.match(r"^lock\s*\((.+)\)\s*\{?$", s)
    if found:
        return "other", f"Takes the lock on `{short(found.group(1))}`"
    found = re.match(r"^fixed\s*\((.+)\)\s*\{?$", s)
    if found:
        return "other", f"Holds `{short(found.group(1))}` still in memory"
    if s.rstrip("{ ") in ("unsafe", "checked", "unchecked"):
        return "other", "Runs this block"
    found = re.match(r"^yield\s+return\s+(.+)$", s)
    if found:
        return "return", f"Hands out `{short(found.group(1))}`, then pauses here"
    if s == "yield break":
        return "return", "Ends the sequence"
    found = re.match(r"^goto\s+(.+)$", s)
    if found:
        return "other", f"Jumps to `{short(found.group(1))}`"
    found = re.match(r"^where\s+(\w+)\s*:", s)
    if found:
        return "other", f"Limits what `{found.group(1)}` can be"
    found = re.match(r"^(?:[\w<>?\[\].]+\s+)?([A-Za-z_]\w*)\s*=\s*(.+?)\s+switch\s*\{?$", s)
    if found:
        return "assign", f"Picks a value by what `{short(found.group(2), 30)}` is, and stores it in `{found.group(1)}`"
    found = re.match(r"^return\s+(.+?)\s+switch\s*\{?$", s)
    if found:
        return "return", f"Picks the result by what `{short(found.group(1))}` is"
    found = re.match(r"^(_|not\s+[\w.]+|[<>]=?\s*[\w.'-]+|\"[^\"]*\"|'[^']*'|-?\d[\d.]*|"
                     r"[A-Z]\w*(?:\.\w+)*(?:\s+[a-z_]\w*)?(?:\s+when\s+.+?)?)\s*=>\s*(.+?),?$", s)
    if found:
        what = "anything else" if found.group(1) == "_" else f"`{short(found.group(1), 30)}`"
        return "other", f"For {what}, gives `{short(found.group(2), 40)}`"
    found = re.match(r"^from\s+(\w+)\s+in\s+(.+)$", s)
    if found:
        return "other", f"Query: takes each `{found.group(1)}` in `{short(found.group(2))}`"
    found = re.match(r"^(where|select|orderby|group|join|let)\s+(.+)$", s)
    if found:
        word = {"where": "keeps those where", "select": "produces", "orderby": "sorts by",
                "group": "groups", "join": "joins", "let": "names"}[found.group(1)]
        return "other", f"Query: {word} `{short(found.group(2))}`"
    found = CS_PROPERTY.match(s)
    if found:
        return "def", f"Defines the property `{found.group(1)}`"
    found = CS_METHOD.match(s)
    if found:
        return "def", f"Defines the function `{found.group(1) or found.group(2)}`"
    return None


def describe(text, language=""):
    """(kind, sentence) for one line of code with comments removed."""
    s = text.strip().rstrip(";").strip()
    if language == "cs":
        s = re.sub(r"^await\s+(?=foreach\b)", "", s)
    match = CONTROL.match(s)
    if language == "cs":
        if match and match.group(1) in ("select", "match", "loop", "begin", "until", "unless",
                                        "elsif", "elif", "rescue"):
            match = None                    # ordinary words in C#
        special = None if match else csharp(s)
        if special:
            return special
    if match:
        word = " ".join(match.group(1).split())
        what = short(condition(s, match.group(1)).rstrip("{").strip()) if word not in (
            "else", "try", "finally", "do", "begin", "loop") else ""
        if word == "if":
            return "if", f"Checks whether `{what}`"
        if word == "unless":
            return "other", f"Runs the block unless `{what}`"
        if word in ("else if", "elseif", "elsif", "elif"):
            return "if", f"Otherwise, checks whether `{what}`"
        if word in ("while", "until"):
            return "while", (f"Repeats while `{what}`" if word == "while" else f"Repeats until `{what}`")
        if word in ("for", "foreach"):
            return "for", f"Loops: `{what}`"
        if word == "loop":
            return "other", "Repeats until something stops it"
        if word in ("switch", "match", "select"):
            return "match", f"Picks a case for `{what}`" if what else "Picks whichever case is ready"
        if word in ("try", "begin"):
            return "try", "Starts a block whose errors are handled below"
        if word in ("catch", "rescue"):
            return "other", "Handles the error"
        return "other", "Otherwise" if word == "else" else "Runs this block"
    if DEFINES.match(s):
        kind, name = DEFINES.match(s).groups()
        return "def", f"Defines the {'function' if kind in ('def', 'fn', 'func', 'function') else kind} `{name or ''}`"
    if re.search(r"\.(each|each_with_index|map|select|times|forEach)\b.*(\bdo\b|\{)\s*(\|[^|]*\|)?\s*$", s):
        return "for", f"Loops: `{short(s)}`"
    special = idiom(s)
    if special:
        return special
    if re.match(r"^return\b", s):
        value = s[6:].strip()
        return "return", f"Prepares the result `{short(value)}`" if value else "Leaves the function"
    if re.match(r"^(throw|raise|panic!?)\b", s):
        return "raise", f"Raises an error: `{short(s.split(None, 1)[-1])}`"
    if s in ("break", "continue", "next"):
        return "other", "Stops the loop early" if s == "break" else "Skips to the next loop turn"
    augmented = AUGMENT.match(s)
    if augmented:
        target, op, value = (short(x, 30) for x in augmented.groups())
        words = {"+=": "Adds `{v}` to `{t}`", "-=": "Subtracts `{v}` from `{t}`",
                 "*=": "Multiplies `{t}` by `{v}`", "/=": "Divides `{t}` by `{v}`",
                 ".=": "Appends `{v}` to `{t}`", "??=": "Sets `{t}` to `{v}` if it has no value"}
        return "assign", words.get(op, "Updates `{t}` using `{v}`").format(t=target, v=value)
    if re.match(r"^\S+(\+\+|--)$|^(\+\+|--)\S+$", s):
        return "assign", f"{'Adds 1 to' if '++' in s else 'Takes 1 from'} `{short(s.strip('+-'))}`"
    assign = ASSIGN.search(s)
    left = value = ""
    if assign:
        left, value = s[:assign.start()].strip(), s[assign.end():].strip()
        left = re.sub(r"^(?:(?:export|const|let|var|final|auto|mut|static)\s+)+", "", left)
    if assign and (left.startswith(("(", "[", "{")) or not CALL.match(left or "x")):
        if not left.startswith(("[", "{", ":", "(")):
            left = re.split(r"(?<!:):(?!:)", left)[0].strip()
        typed = re.match(r"^.*[\w>*&]\s+[*&]*([A-Za-z_]\w*)\s*\[\d*\]$", left)     # int prices[4]
        if typed:
            left = typed.group(1)
        name = left if left.startswith(("[", "{", "(")) else (DECLARED.search(left) or [left, left])[1]
        name, value = short(name, 30), short(value.rstrip("{").strip() or value)
        if re.match(r"^(-?[\d.]+|\"[^\"]*\"|'[^']*'|true|false|null|nil|None|\[\]|\{\}|\$?[A-Za-z_]\w*|\[[^()]*\])$", value):
            return "assign", f"Stores `{value}` in `{name}`"
        verb = "Calls" if CALL.match(value) else "Works out"
        return "assign", f"{verb} `{value}` and stores it in `{name}`"
    if CALL.match(s):
        if PRINTS.match(s):
            return "call", "Prints to the console"
        return "call", f"Calls `{short(s)}`"
    if re.match(r"^(?:[\w:<>\*&\[\]]+\s+)+[A-Za-z_]\w*(\[[^\]]*\])?$", s):
        return "declare", f"Declares `{short(s)}`"
    return "other", f"Runs `{short(s)}`"


def block_end(code, start):
    """Index of the last line indented deeper than line `start` (0-based)."""
    level = indent(code[start])
    end = start
    for j in range(start + 1, len(code)):
        s = code[j].strip()
        if not s:
            continue
        if indent(code[j]) <= level and s != "{":
            break
        end = j
    return end


def header_line(lines, line):
    """The line (1-based) that opens the function containing `line`."""
    i = max(0, min(line - 1, len(lines) - 1))
    level = indent(lines[i])
    for j in range(i - 1, -1, -1):
        s = lines[j].strip()
        if not s or indent(lines[j]) >= level:
            continue
        if s == "{":                    # brace on its own line
            while j > 0 and lines[j].strip() in ("{", ""):
                j -= 1
            s = lines[j].strip()
        if DEFINES.match(s) or ("(" in s and not CONTROL.match(s)):
            return j + 1
        level = indent(lines[j])
    return line


def title_for(statements, language=""):
    kinds = [describe(s, language) for s in statements]
    first_kind, first_text = kinds[0]
    first = statements[0].strip()
    target = re.search(r"`(.*)`", first_text)
    target = short(target.group(1), 34) if target else ""
    if first_kind == "if":
        return f"Check {target}"
    if first_kind == "for":
        return f"Loop: {target}"
    if first_kind == "while":
        return first_text.replace("Repeats", "Repeat").replace("`", "")
    if first_kind == "try":
        return "Try, and handle errors"
    if first_kind == "match":
        return f"Choose by {target}"
    if first_kind == "def":
        named = DEFINES.match(first)
        return "Define " + ((named.group(2) if named and language != "cs" else target) or "a block")
    if kinds[-1][0] == "return":
        return "Return the result" if len(kinds) == 1 else "Finish and return"
    if first_kind == "raise":
        return "Raise an error"
    names = [m.group(1) for kind, text in kinds if kind == "assign"
             for m in [re.search(r"(?:in|to|from) `([^`]*)`$|^(?:Multiplies|Divides|Updates) `([^`]*)`", text)]
             if m and m.group(1)]
    if names:
        return "Set " + ", ".join(list(dict.fromkeys(names))[:3])
    calls = [s.strip().split("(")[0] for s, (kind, _) in zip(statements, kinds) if kind == "call"]
    return "Call " + ", ".join(calls[:2]) if calls else "Steps"


def function(info, header):
    """Sections of the function opened at line `header`, or of the whole file."""
    code, comments = info["code"], info["comments"]
    if header is None:
        first, last = 0, len(code) - 1
    else:
        first, last = header, block_end(code, header - 1)
    body = [i for i in range(first, last + 1) if code[i].strip() and code[i].strip() != "{"]
    if not body:
        return {"doc": "", "sections": []}
    base = min(indent(code[i]) for i in body)
    starts = [i for i in body if indent(code[i]) == base and not CLOSER.match(code[i].strip())]
    groups, previous_compound = [], True
    for n, i in enumerate(starts):
        end = (starts[n + 1] - 1) if n + 1 < len(starts) else last
        while end > i and not code[end].strip():
            end -= 1
        above = []
        j = i - 1
        while j >= first and comments[j] and not code[j].strip():
            above.insert(0, comments[j])
            j -= 1
        comment = above[0] if above else ""
        blank = i > first and not info["lines"][i - 1].strip()
        compound = any(indent(code[k]) > base for k in range(i + 1, end + 1) if code[k].strip())
        joins = compound and not previous_compound and not comment and not blank \
            and groups and groups[-1]["comment"]
        if not joins and (not groups or compound or previous_compound or comment or blank):
            groups.append({"comment": comment, "start": i, "end": end, "texts": [code[i]]})
        else:
            groups[-1]["end"] = end
            groups[-1]["texts"].append(code[i])
        previous_compound = compound
    return {"doc": "", "sections": [
        {"start": g["start"] + 1, "end": g["end"] + 1,
         "title": g["comment"] or title_for(g["texts"], info.get("language", ""))}
        for g in groups]}


def analyze(source, language):
    lines = source.split("\n")
    code, comments = strip_comments(lines, language)
    notes, stmt = {}, {}
    for i, text in enumerate(code):
        s = text.strip()
        if not s or re.match(r"^[{}()\[\];,]*$|^end\b|^#", s):
            continue
        kind, sentence = describe(s, language)
        note = {"kind": kind, "text": sentence}
        end = block_end(code, i)
        if end > i and kind in ("if", "for", "while"):
            inside = [j for j in range(i + 1, end + 1) if code[j].strip() not in ("", "{", "}")]
            if inside:
                note["body"] = [inside[0] + 1, inside[-1] + 1]
        notes[i + 1] = note
        # Only lines that certainly run are faded when they did not.
        if kind in ("if", "for", "while", "return", "raise", "assign", "call"):
            stmt[i + 1] = i + 1
    return {"lines": lines, "code": code, "comments": comments, "language": language,
            "notes": notes, "stmt": stmt, "functions": {}}
