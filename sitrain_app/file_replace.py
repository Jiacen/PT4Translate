"""Preview and apply literal text replacements within one immutable Office file."""
import hashlib
import json
import re
import shutil
import zipfile
from pathlib import Path

from fastapi import HTTPException
from lxml import etree

from . import db
from .review_versions import current_version, serialized
from .storage import checksum, file_dir

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
A = 'http://schemas.openxmlformats.org/drawingml/2006/main'
PARAGRAPHS = {f'{{{W}}}p', f'{{{A}}}p'}
TEXT = {f'{{{W}}}t', f'{{{A}}}t'}
WORD_PARTS = re.compile(r'^word/(?:(?:document|header\d+|footer\d+|footnotes|endnotes|comments)\.xml|(?:diagrams|charts)/[^/]+\.xml)$')
PPT_PARTS = re.compile(r'^ppt/(?:slides|slideMasters|slideLayouts|notesSlides|diagrams|charts)/[^/]+\.xml$')


def _guard(file_id):
    file = db.row('SELECT * FROM files WHERE id=?', (file_id,))
    if not file:
        raise HTTPException(404, '文件不存在')
    if file['status'] == 'deleted':
        raise HTTPException(410, '文件已删除')
    if file['status'] != 'review':
        raise HTTPException(409, '请先点击“继续校对”，再执行当前文件查找替换')
    if file['kind'] not in {'word', 'powerpoint'}:
        raise HTTPException(415, '当前文件查找替换支持 Word 和 PPT')
    if db.row("SELECT id FROM tasks WHERE file_id=? AND status IN ('queued','running') LIMIT 1", (file_id,)):
        raise HTTPException(409, '文件正在处理，请完成后再替换')
    return file


def _word_snapshot(file, version, units, state):
    """Build current saved wording in a cache, without changing version history."""
    if not units:
        return Path(version['path'])
    from .documents import rebuild
    cache = file_dir(file['id']) / 'replace_preview' / state[:20]
    manifest = cache / 'ready.json'
    try:
        saved = json.loads(manifest.read_text(encoding='utf-8'))
        snapshot = (cache / saved['path']).resolve()
        if saved['state'] == state and snapshot.is_relative_to(cache.resolve()) and checksum(snapshot) == saved['checksum']:
            return snapshot
    except (OSError, ValueError, KeyError):
        pass
    source_json = (file.get('preflight') or {}).get('source_json')
    if not source_json:
        raise HTTPException(409, 'Word 校对定位数据尚未就绪，请重新打开文件后再试')
    cache.mkdir(parents=True, exist_ok=True)
    source = cache / 'source.docx'
    extraction = cache / 'src.json'
    shutil.copyfile(version['path'], source)
    shutil.copyfile(source_json, extraction)
    snapshot = rebuild(source, extraction, units, cache / 'out', file['source_language'], file['target_language'])
    manifest.write_text(json.dumps({'state': state, 'path': str(snapshot.relative_to(cache)),
                                   'checksum': checksum(snapshot)}), encoding='utf-8')
    return snapshot


def _text_nodes(paragraph):
    nodes = []
    for node in paragraph.iter():
        if node.tag not in TEXT | {f'{{{W}}}tab', f'{{{W}}}br', f'{{{A}}}br'}:
            continue
        parent = next((item for item in node.iterancestors() if item.tag in PARAGRAPHS), None)
        if parent is not paragraph:
            continue
        nodes.append((node if node.tag in TEXT else None,
                      node.text or '' if node.tag in TEXT else '\t' if node.tag == f'{{{W}}}tab' else '\n'))
    return nodes


def _replace_nodes(nodes, matches, replacement):
    spans, offset = [], 0
    for node, text in nodes:
        spans.append((node, offset, offset + len(text)))
        offset += len(text)
    for match in reversed(matches):
        affected = [(node, start, end) for node, start, end in spans if node is not None and start < match.end() and end > match.start()]
        if not affected:
            continue
        first, start, _ = affected[0]
        last, last_start, _ = affected[-1]
        prefix = (first.text or '')[:match.start() - start]
        suffix = (last.text or '')[match.end() - last_start:]
        if first is last:
            first.text = prefix + replacement + suffix
        else:
            first.text = prefix + replacement
            for node, _, _ in affected[1:-1]:
                node.text = ''
            last.text = suffix
        for node, _, _ in affected:
            if node.tag == f'{{{W}}}t' and (node.text or '') != (node.text or '').strip():
                node.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')


def _scan(source, find, replace, case_sensitive):
    if not find or find == replace or any(c in find + replace for c in '\n\r\t'):
        raise HTTPException(422, '请输入不同的查找词与替换词，不支持跨段落、换行或制表符查找')
    pattern = re.compile(re.escape(find), 0 if case_sensitive else re.IGNORECASE)
    changes, parts = [], {}
    matcher = WORD_PARTS if source.suffix.lower() == '.docx' else PPT_PARTS
    with zipfile.ZipFile(source) as package:
        for name in package.namelist():
            if not matcher.fullmatch(name):
                continue
            if package.getinfo(name).file_size > 20 * 1024 * 1024:
                raise HTTPException(422, '文档文字部分过大，无法安全执行批量替换')
            root = etree.fromstring(package.read(name), etree.XMLParser(resolve_entities=False, no_network=True))
            for index, paragraph in enumerate(node for node in root.iter() if node.tag in PARAGRAPHS):
                nodes = _text_nodes(paragraph)
                text = ''.join(value for _, value in nodes)
                matches = list(pattern.finditer(text))
                if not matches:
                    continue
                slide = re.fullmatch(r'ppt/slides/slide(\d+)\.xml', name)
                label = ('Word 正文' if name == 'word/document.xml' else 'Word 页眉' if '/header' in name
                         else 'Word 页脚' if '/footer' in name else '脚注' if '/footnotes' in name
                         else '尾注' if '/endnotes' in name else '批注' if '/comments' in name
                         else '备注' if '/notesSlides/' in name else '母版' if '/slideMasters/' in name
                         else '版式' if '/slideLayouts/' in name else '图示/图表文字')
                location = f'PPT 第 {slide[1]} 页，第 {index + 1} 段' if slide else f'{label} 第 {index + 1} 段'
                changes.append({'part': name, 'index': index, 'page': int(slide[1]) if slide else None,
                                'location': location, 'before': text, 'after': pattern.sub(lambda _: replace, text), 'count': len(matches)})
                _replace_nodes(nodes, matches, replace)
                parts[name] = root
                if len(changes) > 10000:
                    raise HTTPException(422, '命中段落超过 10,000，请使用更具体的查找词')
    return pattern, changes, {name: etree.tostring(root, xml_declaration=True, encoding='UTF-8', standalone=True) for name, root in parts.items()}


def _plan(file_id, find, replace, case_sensitive):
    file = _guard(file_id)
    version = current_version(file_id)
    source = Path(version['path'])
    if source.suffix.lower() not in {'.docx', '.pptx'}:
        raise HTTPException(415, '请使用转换后的 DOCX/PPTX 校对版本')
    digest = checksum(source)
    if digest != version['checksum']:
        raise HTTPException(409, '文件已在平台外发生变化，请重新打开后再检查')
    units = db.rows('SELECT * FROM translation_units WHERE file_id=? ORDER BY id', (file_id,))
    stamp = [file_id, version['id'], digest, file['source_language'], file['target_language'],
             [(u['id'], u['revision'], u['status'], u['human_text'], u['machine_text']) for u in units]]
    state = hashlib.sha256(json.dumps(stamp, ensure_ascii=False).encode()).hexdigest()
    token = hashlib.sha256(json.dumps([state, find, replace, case_sensitive], ensure_ascii=False).encode()).hexdigest()
    if file['kind'] == 'word':
        source = _word_snapshot(file, version, units, state)
    pattern, changes, parts = _scan(source, find, replace, case_sensitive)
    return version, units, pattern, changes, parts, token, source


@serialized
def preview(file_id, find, replace, case_sensitive=True):
    file = _guard(file_id)
    version, _, _, changes, _, token, _ = _plan(file_id, find, replace, case_sensitive)
    return {'file_id': file_id, 'file_name': file['original_name'], 'version_id': version['id'],
            'preview_token': token, 'match_count': sum(row['count'] for row in changes),
            'paragraph_count': len(changes), 'items': changes[:100], 'shown': min(100, len(changes))}


@serialized
def apply(file_id, find, replace, case_sensitive, preview_token):
    from .pipeline import _terms, _qa_issues
    file = _guard(file_id)
    version, units, pattern, changes, parts, token, source = _plan(file_id, find, replace, case_sensitive)
    if token != preview_token:
        raise HTTPException(409, '预览后文件或译文已变化，请重新预览后再确认')
    if not changes:
        raise HTTPException(409, '没有需要替换的内容')
    output = file_dir(file_id) / 'review' / db.new_id() / Path(version['path']).name
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(output, 'x', zipfile.ZIP_DEFLATED) as target:
        for info in original.infolist():
            target.writestr(info, parts.get(info.filename, original.read(info.filename)))
    if output.suffix.lower() == '.docx':
        from docx import Document
        Document(output)
    else:
        from pptx import Presentation
        Presentation(output)
    metadata = {**(version.get('metadata') or {}), 'base_version': version['id'], 'edit_kind': 'find_replace'}
    if output.suffix.lower() == '.docx':
        metadata['word_text_review'] = True
    # Master/layout edits may affect every slide; invalidate all slide previews.
    with zipfile.ZipFile(output) as package:
        pages = [int(m[1]) for name in package.namelist() if (m := re.fullmatch(r'ppt/slides/slide(\d+)\.xml', name))]
    metadata['edited_pages'] = pages
    identifier, now = db.new_id(), db.utcnow()
    _, engine = _terms(file.get('project_id'), file['source_language'], file['target_language'])
    with db.connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        for unit in units:
            if unit['unit_type'] == 'office_image_ocr':
                continue
            old = unit['human_text'] if unit['human_text'] is not None else unit['machine_text'] or unit['source_text']
            if not pattern.search(old):
                continue
            text = pattern.sub(lambda _: replace, old)
            issues = _qa_issues(unit, engine, text)
            conn.execute("UPDATE translation_units SET human_text=?,status='modified',revision=revision+1,qa_json=?,updated_at=? WHERE id=? AND file_id=?",
                         (text, json.dumps(issues, ensure_ascii=False), now, unit['id'], file_id))
        for row in changes:
            conn.execute('INSERT INTO review_changes(id,file_id,page,object_id,source_text,before_text,after_text,change_type,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
                         (db.new_id(), file_id, row['page'] or 0, row['part'] + ':' + str(row['index']), '', row['before'], row['after'], 'find_replace', now))
        sequence = conn.execute("SELECT COALESCE(MAX(sequence),0)+1 FROM file_versions WHERE file_id=? AND version_type='review'", (file_id,)).fetchone()[0]
        conn.execute("INSERT INTO file_versions(id,file_id,version_type,sequence,path,checksum,size,metadata_json,created_at) VALUES(?,?,'review',?,?,?,?,?,?)",
                     (identifier, file_id, sequence, str(output.resolve()), checksum(output), output.stat().st_size, json.dumps(metadata), now))
        conn.execute('UPDATE files SET updated_at=? WHERE id=?', (now, file_id))
    return {'file_id': file_id, 'version_id': identifier, 'replaced': sum(row['count'] for row in changes), 'paragraph_count': len(changes)}
