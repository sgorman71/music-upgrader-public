"""Validate local documentation links, code references and fenced examples."""
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]


def headings(text):
    result, seen = set(), {}
    for title in re.findall(r'^#{1,6}\s+(.+?)\s*#*$', text, re.M):
        slug = re.sub(r'[^\w\s-]', '', title.lower()).replace(' ', '-')
        number = seen.get(slug, 0)
        seen[slug] = number + 1
        result.add(slug + (f'-{number}' if number else ''))
    return result


def check(root=ROOT):
    errors = []
    documents = [root / 'README.md', root / 'AGENTS.md', *sorted((root / 'docs').rglob('*.md'))]
    for path in documents:
        text = path.read_text()
        fence = None
        visible = []
        for number, line in enumerate(text.splitlines(), 1):
            marker = re.match(r'^\s*(`{3,}|~{3,})(.*)$', line)
            if marker:
                if fence is None:
                    fence = marker[1]
                    if not marker[2].strip():
                        errors.append(f'{path.relative_to(root)}:{number}: code fence needs a language')
                elif marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                    fence = None
                continue
            if fence is None:
                visible.append(line)
        if fence:
            errors.append(f'{path.relative_to(root)}: unclosed code fence')
        prose = '\n'.join(visible)
        targets = re.findall(r'\[[^\]]*\]\(([^)]+)\)', prose)
        targets += re.findall(r'^\[[^\]]+\]:\s*(\S+)', prose, re.M)
        for raw in targets:
            url = urlsplit(raw.strip('<>').split(' "', 1)[0])
            if url.scheme or url.netloc:
                continue
            target = (path.parent / unquote(url.path)).resolve() if url.path else path
            if not target.exists():
                errors.append(f'{path.relative_to(root)}: broken link {raw}')
            elif url.fragment and target.suffix == '.md' and unquote(url.fragment) not in headings(target.read_text()):
                errors.append(f'{path.relative_to(root)}: missing heading {raw}')
        for reference in re.findall(r'\b((?:scripts|src|docs|migrations|\.github)/[\w./-]+\.(?:py|sh|md|ya?ml|json|svg))\b', text):
            if not (root / reference).exists():
                errors.append(f'{path.relative_to(root)}: missing code reference {reference}')
    return errors, len(documents)


if __name__ == '__main__':
    problems, count = check()
    if problems:
        raise SystemExit('\n'.join(problems))
    print(f'Documentation checks passed ({count} Markdown files).')
