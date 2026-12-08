"""Saneamento do markup de widget do ChatGPT (porte Python do stripWidgets do front)."""
import re

ICONS = {'alarm-clock': '⏰', 'alert-triangle': '⚠️', 'arrow-right': '→', 'check': '✓',
         'sun': '☀️', 'moon': '🌙', 'info': 'ℹ️', 'clock': '🕒', 'calendar': '📅', 'search': '🔎'}
DROP_SELF = {'Cite', 'Citation', 'AsyncImage', 'Sources', 'Source', 'Logo'}
STRUCT = {'box', 'row', 'col', 'column', 'stack', 'card', 'text', 'badge', 'button',
          'checkbox', 'radio', 'radio-group', 'label', 'span', 'div', 'section',
          'group', 'list', 'list-item', 'tabs', 'tab', 'progress', 'progress-bar',
          'divider', 'hr'}


def _parse_tag(s, start):
    j, q, depth = start + 1, None, 0
    while j < len(s):
        ch = s[j]
        if q:
            if ch == '\\':
                j += 2
                continue
            if ch == q:
                q = None
        elif ch in '"\'`':
            q = ch
        elif ch in '{([':
            depth += 1
        elif ch in '})]':
            depth -= 1
        elif ch == '>' and depth <= 0:
            break
        j += 1
    return s[start:j + 1], j + 1


def _attr(tag, attr):
    m = re.search(attr + r'\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|\{([^}]*)\})', tag)
    if not m:
        return ''
    return (m.group(1) or m.group(2) or m.group(3) or '').strip('"\'`')


def sanitize(s):
    out, i = [], 0
    while i < len(s):
        lt = s.find('<', i)
        if lt < 0:
            out.append(s[i:])
            break
        out.append(s[i:lt])
        tag, nxt = _parse_tag(s, lt)
        m = re.match(r'<\s*(/?)\s*([A-Za-z][\w.-]*)', tag)
        if not m:
            out.append(tag)
            i = nxt
            continue
        name = m.group(2)
        i = nxt
        low = name.lower()
        if low in STRUCT or name in STRUCT:
            continue
        if name == 'icon':
            out.append(ICONS.get(_attr(tag, 'name'), ''))
            continue
        if name in DROP_SELF:
            continue
        if name == 'Entity':
            v = _attr(tag, 'value')
            out.append(v if v and '.' not in v else '[local]')
            continue
        out.append('[' + name + ']')
    t = ''.join(out)
    t = re.sub(r'^[ \t]*\{@body[ \t]*([\s\S]*?)\}[ \t]*$', r'\1', t, flags=re.M)
    t = re.sub(r'^[ \t]*\{[#/:][a-z]+[^}]*\}[ \t]*$', '', t, flags=re.M)
    t = re.sub(r'\{[#/:](?:each|if|await|key)[^}]*\}', '', t)
    t = re.sub(r'\n[ \t]*\}[ \t]*(?=\n)', '\n', t)
    t = re.sub(r'^[ \t]*\{[^{}\n]{1,160}\}[ \t]*$', '', t, flags=re.M)
    t = re.sub(r'\{[A-Za-z_$][\w$.]*\}', '', t)
    t = re.sub(r'^[ \t]*(?:de[ \t]*)+$', '', t, flags=re.M)
    t = re.sub(r'^[ \t]+$', '', t, flags=re.M)
    t = re.sub(r'\n{3,}', '\n\n', t)
    return t.strip()
