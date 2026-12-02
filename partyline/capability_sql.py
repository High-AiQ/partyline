"""Conservative parsers for row identifiers in SQLite trace statements."""

import re


def _split_values(source):
    """Split a VALUES list without treating quoted or nested commas as separators."""
    values, start, depth, quote = [], 0, 0, None
    index = 0
    while index < len(source):
        char = source[index]
        if quote:
            if char == quote:
                if index + 1 < len(source) and source[index + 1] == quote:
                    index += 1
                else:
                    quote = None
        elif char in "'\"`":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            values.append(source[start:index].strip())
            start = index + 1
        index += 1
    values.append(source[start:].strip())
    return values


def literal(value):
    value = value.strip()
    if value.upper() == "NULL":
        return None
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1].replace(value[0] * 2, value[0])
    return value if re.fullmatch(r"[A-Za-z0-9_.:-]+", value) else None


def where_value(statement, column):
    where = re.split(r"\bwhere\b", statement, maxsplit=1, flags=re.I)
    if len(where) != 2 or re.search(r"\bor\b", where[1], re.I):
        return None
    match = re.search(
        rf"\bwhere\s+[^;]*?\b{column}\s*=\s*('(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|[^\s;,]+)",
        statement, re.I)
    return literal(match.group(1)) if match else None


def insert_value(statement, table, column):
    match = re.search(
        rf"\binsert(?:\s+or\s+\w+)?\s+into\s+['\"`\[]?{table}['\"`\]]?\s*"
        r"\(([^)]*)\)\s*values\s*\((.*)\)", statement, re.I | re.S)
    if not match:
        return None
    columns = [part.strip().strip('"`[]').lower() for part in match.group(1).split(",")]
    if column not in columns:
        return None
    values = _split_values(match.group(2))
    if len(values) != len(columns):  # multi-row VALUES or an ambiguous expression
        return None
    index = columns.index(column)
    return literal(values[index]) if index < len(values) else None
