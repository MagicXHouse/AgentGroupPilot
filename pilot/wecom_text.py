"""Formatting for outgoing text. The transport keeps its live socket across updates."""


def message_parts(text, limit=1800):
    """Conservative phone-sized UTF-8 messages, with a lossless body."""
    if limit < 64:
        raise ValueError('消息分段上限过小')
    raw = text.encode('utf-8')
    if len(raw) <= limit:
        return [text]
    # Reserve space for even a six-digit part number and total.
    width = limit - 32
    parts = []
    start = 0
    while len(raw) - start > width:
        chunk = raw[start:start+width].decode('utf-8', 'ignore')
        # Keep paragraphs, then lines, then sentences together where possible.
        for marks in (('\n\n',), ('\n',), ('。','！','？','；','. ','! ','? '), ('，','、',' ')):
            end = max((p + len(mark) for mark in marks if (p := chunk.rfind(mark)) >= 0), default=0)
            if end >= len(chunk)//2:
                chunk = chunk[:end]
                break
        parts.append(chunk)
        start += len(chunk.encode('utf-8'))
    parts.append(raw[start:].decode('utf-8'))
    return [f'（{n}/{len(parts)}）\n{body}' for n,body in enumerate(parts,1)]
