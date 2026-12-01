"""Unambiguous byte boundaries for deletion from the studio's human-readable prompt log."""
import base64
import hashlib
import re
import uuid


TITLE = "# 生成记录\n\n".encode()
_HEADER = re.compile(rb"(?m)^<!-- studio-entry-v1 ([a-f0-9]{32}) (\S+) (\d{1,12}) ([a-f0-9]{64}) -->\n")


def encode_record(filename, content):
    token = uuid.uuid4().hex.encode()
    name = base64.urlsafe_b64encode(filename.encode())
    data = content.encode()
    digest = hashlib.sha256(data).hexdigest().encode()
    header = b" ".join((b"<!-- studio-entry-v1", token, name, str(len(data)).encode(), digest, b"-->\n"))
    return header + data + b"\n<!-- /studio-entry " + token + b" -->\n"


def _framed_records(data):
    offset = 0
    while match := _HEADER.search(data, offset):
        token, encoded_name, length, digest = match.groups()
        start = match.end()
        end = start + int(length)
        footer = b"\n<!-- /studio-entry " + token + b" -->\n"
        offset = start
        if not data.startswith(footer, end) or hashlib.sha256(data[start:end]).hexdigest().encode() != digest:
            continue
        try:
            name = base64.b64decode(encoded_name, altchars=b"-_", validate=True).decode()
        except ValueError:
            continue
        offset = end + len(footer)
        yield name, token.decode(), match.start(), offset


def _legacy_records(data):
    """Accept the old writer's complete grammar, or leave the legacy region untouched."""
    lines = data.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    try:
        lines = [line.decode("utf-8").rstrip("\r\n") for line in lines]
    except UnicodeError:
        return []
    i = 0
    if lines and lines[0] == "# 生成记录":
        i += 1
    records = []
    while i < len(lines):
        while i < len(lines) and not lines[i]:
            i += 1
        if i == len(lines):
            break
        start = i
        if not re.fullmatch(r"## [^/\\\r\n]+\.png", lines[i]):
            return []
        name = lines[i][3:]
        i += 1
        fields = []
        while i < len(lines) and lines[i].startswith("- "):
            fields.append(lines[i].split(":", 1)[0])
            i += 1
        if not {"- 时间", "- 工具/接口", "- 尺寸", "- 提示词类型"}.issubset(fields):
            return []
        while True:
            while i < len(lines) and not lines[i]:
                i += 1
            if i >= len(lines) or lines[i] != "```text":
                return []
            i += 1
            while i < len(lines) and lines[i] != "```":
                i += 1
            if i == len(lines):
                return []
            i += 1
            while i < len(lines) and not lines[i]:
                i += 1
            if i < len(lines) and lines[i] in ("扩写前提示词:", "修正提示词:"):
                i += 1
                continue
            break
        block = data[offsets[start]:offsets[i]]
        records.append((name, "old:" + hashlib.sha256(block.rstrip(b"\r\n")).hexdigest(), offsets[start], offsets[i]))
    return records


def find_record(data, filename, token=None):
    framed = list(_framed_records(data))
    matches = [row for row in framed if row[0] == filename and (token is None or row[1] == token)]
    if token is None or token.startswith("old:"):
        prefix = data[:framed[0][2]] if framed else data
        matches += [row for row in _legacy_records(prefix)
                    if row[0] == filename and (token is None or row[1] == token)]
    return matches[0] if len(matches) == 1 else None


def just_written_record(data, filename):
    """The caller holds the output lock and has just appended exactly one frame."""
    return next((row for row in _framed_records(data)
                 if row[0] == filename and row[3] == len(data)), None)
