# -*- coding: utf-8 -*-
"""按 [[ ]] 深度配平删除 File/Image/Category 块。

说明文字里常嵌套 [[链接]]，用非贪婪正则删块会从内层的 ]] 提前截断，
把该条目后面的正文（如"飾演某角色（英文名），职业"）一起吃掉——实测踩过这个坑。
"""
TARGETS = ("file", "image", "category", "video", "audio", "bild")


def drop_bracket_blocks(text, targets=TARGETS):
    out, i, n = [], 0, len(text)
    while i < n:
        if text.startswith("[[", i):
            j, depth = i + 2, 1
            head = text[i + 2:i + 14].lower()
            hit = any(head.startswith(t) for t in targets)
            while j < n and depth:
                if text.startswith("[[", j):
                    depth += 1
                    j += 2
                elif text.startswith("]]", j):
                    depth -= 1
                    j += 2
                else:
                    j += 1
            if hit:
                i = j
                continue
        out.append(text[i])
        i += 1
    return "".join(out)
