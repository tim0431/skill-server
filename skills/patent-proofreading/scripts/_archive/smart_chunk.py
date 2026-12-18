#!/usr/bin/env python3
"""
smart_chunk.py — 专利说明书智能分块工具

将说明书原文/译文按段落分块，块间重叠，防止跨段落错误遗漏。
灵感源自 awesome_proofreading_auto 的分块策略。

Chunk size: 40 paragraphs (默认)
Overlap:    10 paragraphs (默认)

Usage:
    # 只用原文分块
    python3 scripts/smart_chunk.py 原文.txt --lang ja -o workspace/{案号}/

    # 原文+译文同时分块（推荐）
    python3 scripts/smart_chunk.py 原文.txt 译文.txt -o workspace/{案号}/
"""

import argparse
import json
import os
import re
import sys


def parse_paragraphs(text):
    """按空行或连续换行分割段落，返回非空段落列表。

    适配两种格式：
    1. 空行分隔（常见于译文/docx 转换后）
    2. 日文专利格式：以「【数字】」开头的编号段落（如 【0001】, 【0116】, 【請求項1】）
    """
    # Step 1: 先按空行初步分段
    raw_paragraphs = []
    for p in re.split(r'\n\s*\n', text.strip()):
        p = p.strip()
        if p:
            raw_paragraphs.append(p)

    # Step 2: 对每个「空行段」内部，再检测日文编号分界符进一步切分
    # 匹配模式：行首出现【数字】或【請求項数字】或【書類名】等日文专利标记
    JP_MARKER = re.compile(r'(?:^|\n)(?=【(?:書類名|技術分野|背景技術|発明内容|附図説明|具体実施方式|請求項\d+|要約|選択図|[０１２３４５６７８９\d]+)】)')

    paragraphs = []
    for raw in raw_paragraphs:
        sub_parts = re.split(JP_MARKER, raw)
        for part in sub_parts:
            part = part.strip()
            if part:
                paragraphs.append(part)

    return paragraphs


def chunk_paragraphs(paragraphs, chunk_size=40, overlap=10):
    """
    将段落列表分块。

    Returns:
        list of (start_idx, end_idx, text): 每个元素是 (起始索引, 结束索引, 块文本)
        索引从 0 开始，end_idx 是开区间（即实际段落为 start_idx ~ end_idx-1）
    """
    if not paragraphs:
        return []

    chunks = []
    start = 0
    total = len(paragraphs)

    while start < total:
        end = min(start + chunk_size, total)
        chunk_text = '\n\n'.join(paragraphs[start:end])
        chunks.append((start, end, chunk_text))

        if end == total:
            break

        # v4.2.5：overlap >= chunk_size 时 start 不再前进 → 无限增长直至 OOM。
        # 默认 40/40 就会触发，必须在循环外拦住（此处兜底为 0 重叠）。
        if overlap >= chunk_size:
            overlap = 0
        # 下一个块从 end - overlap 开始
        start = end - overlap
        if start < 0:
            start = 0

    return chunks


def is_paragraph_in_overlap(paragraph_idx, chunk_start, chunk_end, chunks, chunk_index):
    """
    判断指定段落是否属于当前 chunk 的重叠区。
    """
    if chunk_index > 0:
        prev_chunk = chunks[chunk_index - 1]
        if paragraph_idx < prev_chunk[1] and paragraph_idx >= prev_chunk[0]:
            return True
    if chunk_index < len(chunks) - 1:
        next_chunk = chunks[chunk_index + 1]
        if paragraph_idx >= next_chunk[0] and paragraph_idx < next_chunk[1]:
            return True
    return False


def main():
    parser = argparse.ArgumentParser(
        description='专利说明书智能分块工具 — 40段/块，10段重叠'
    )
    parser.add_argument('input_file', help='原文文件路径')
    parser.add_argument('translation_file', nargs='?', default=None,
                        help='译文文件路径（可选，推荐同时分块）')
    parser.add_argument('--lang', choices=['ja', 'en'], default='ja',
                        help='原文语言（单独分块时使用，默认ja）')
    parser.add_argument('--output', '-o', required=True,
                        help='输出目录（如 workspace/{案号}/）')
    parser.add_argument('--chunk-size', type=int, default=40,
                        help='每块段落数（默认40）')
    parser.add_argument('--overlap', type=int, default=10,
                        help='块间重叠段落数（默认10）')

    args = parser.parse_args()

    # 创建输出目录
    chunks_dir = os.path.join(args.output, 'chunks')
    os.makedirs(chunks_dir, exist_ok=True)

    # ====== 读取并分块原文 ======
    with open(args.input_file, 'r', encoding='utf-8') as f:
        orig_text = f.read()
    orig_paragraphs = parse_paragraphs(orig_text)
    orig_chunks = chunk_paragraphs(orig_paragraphs, args.chunk_size, args.overlap)

    if not orig_chunks:
        print('⚠️  原文为空，无法分块')
        return 1

    # ====== 读取并分块译文（如果有） ======
    trans_paragraphs = None
    trans_chunks = None
    if args.translation_file:
        with open(args.translation_file, 'r', encoding='utf-8') as f:
            trans_text = f.read()
        trans_paragraphs = parse_paragraphs(trans_text)
        trans_chunks = chunk_paragraphs(trans_paragraphs, args.chunk_size, args.overlap)

        # 校验：原文和译文的段落数应大致匹配（专利译文通常段落一一对应）
        ratio = len(trans_paragraphs) / len(orig_paragraphs) if orig_paragraphs else 1
        if ratio < 0.8 or ratio > 1.2:
            print(f'⚠️  译文段落数({len(trans_paragraphs)})与原文({len(orig_paragraphs)})'
                  f'相差较大(比={ratio:.2f})，分块断点可能不精确')

    # ====== 写入分块文件和 manifest ======
    manifest = []

    for i, (start, end, chunk_text) in enumerate(orig_chunks):
        chunk_id = i + 1
        # 文件名格式: chunk_001_p0001-p0040_src.txt
        fname_base = f'chunk_{chunk_id:03d}_p{start+1:04d}-p{end:04d}'

        # 写入原文块
        src_fname = f'{fname_base}_src.txt'
        src_path = os.path.join(chunks_dir, src_fname)
        with open(src_path, 'w', encoding='utf-8') as f:
            f.write(chunk_text)

        # 标注当前块的重叠区域段落索引
        overlap_paragraphs = []
        core_paragraphs = []
        for p_idx in range(start, end):
            if is_paragraph_in_overlap(p_idx, start, end, orig_chunks, i):
                overlap_paragraphs.append(p_idx)
            else:
                core_paragraphs.append(p_idx)

        entry = {
            'chunk_id': chunk_id,
            'paragraph_start': start,      # 段落起始索引（从0开始）
            'paragraph_end': end,          # 段落结束索引（开区间）
            'paragraph_start_display': start + 1,  # 从1开始显示用
            'paragraph_end_display': end,
            'is_first': i == 0,
            'is_last': i == len(orig_chunks) - 1,
            'core_count': len(core_paragraphs),
            'overlap_count': len(overlap_paragraphs),
            'overlap_with_prev': overlap_paragraphs if i > 0 else [],
            'overlap_with_next': (
                list(range(orig_chunks[i+1][0], end))
                if i < len(orig_chunks) - 1
                else []
            ),
            'src_file': src_fname,
            'trans_file': None,
        }

        # 写入译文块（如果有）
        if trans_chunks and i < len(trans_chunks):
            t_start, t_end, t_chunk_text = trans_chunks[i]
            t_fname = f'{fname_base}_trans.txt'
            t_path = os.path.join(chunks_dir, t_fname)
            with open(t_path, 'w', encoding='utf-8') as f:
                f.write(t_chunk_text)
            entry['trans_file'] = t_fname

        manifest.append(entry)

    # ====== 写入 manifest ======
    manifest_path = os.path.join(args.output, 'chunk_manifest.json')
    manifest_data = {
        'total_chunks': len(orig_chunks),
        'total_paragraphs': len(orig_paragraphs),
        'chunk_size': args.chunk_size,
        'overlap': args.overlap,
        'generated_at': __import__('datetime').datetime.now().isoformat(),
        'chunks': manifest,
    }
    with open(manifest_path, 'w', encoding='utf-8') as f:
        json.dump(manifest_data, f, ensure_ascii=False, indent=2)

    # ====== 输出摘要 ======
    print(f'✅ 分块完成：{len(orig_chunks)} 块')
    print(f'   总段落数：{len(orig_paragraphs)}')
    print(f'   每块大小：{args.chunk_size} 段，重叠 {args.overlap} 段')
    print(f'   块索引：{manifest_path}')
    print(f'   分块目录：{chunks_dir}/')
    for c in manifest:
        overlap_info = ''
        if c['overlap_with_prev']:
            overlap_info += f' ←重叠段{c["overlap_with_prev"][0]+1}-{c["overlap_with_prev"][-1]+1}'
        if c['overlap_with_next']:
            overlap_info += f' →重叠段{c["overlap_with_next"][0]+1}-{c["overlap_with_next"][-1]+1}'
        print(f'   块{c["chunk_id"]:02d}: 段{c["paragraph_start_display"]:04d}-'
              f'{c["paragraph_end_display"]:04d} '
              f'(核心{c["core_count"]}段'
              f'{" +重叠"+str(c["overlap_count"])+"段" if c["overlap_count"] else ""})'
              f'{overlap_info}')

    return 0


if __name__ == '__main__':
    sys.exit(main())
