#!/usr/bin/env python3
"""
LaBSE 跨语言术语译法自动推荐工具

基于 LaBSE（Language-agnostic BERT Sentence Embedding）语义嵌入，
从历史译文语料库中为新术语自动推荐译法。

工作原理：
  1. 加载 LaBSE 模型（支持 109 种语言的跨语言句子嵌入）
  2. 将包含新术语的日文句子和语料库中所有日文句子编码为向量
  3. 通过余弦相似度找到最相似的日文句子
  4. 在对应的中文译文中定位术语译法
  5. 多候选投票，返回最可能的中文译法

这解决了日语 SOV、中文 SVO 语序差异导致的传统统计对齐失效问题——LaBSE
通过语义嵌入跨语言对齐，不依赖语序。

使用方式：
  # 基本用法
  python3 align_terms_labse.py new_terms.csv \
      --corpus-dir /path/to/translated_cases/ \
      -o recommended_translations.csv
  
  # 从候选术语直接推荐
  python3 align_terms_labse.py --from-candidates candidates.csv \
      --corpus-dir /path/to/translated_cases/ \
      -o recommendations.csv
  
  # 仅输出最可能的译法（简洁模式）
  python3 align_terms_labse.py new_terms.csv \
      --corpus-dir /path/to/translated_cases/ \
      --top-k 1 -o best_translations.csv
"""
from __future__ import annotations  # v4.2.0：3.9 下注解不求值，避免 `list | None` 导入即 TypeError

import argparse
import csv
import re
import sys
from pathlib import Path
from collections import defaultdict
from typing import Optional


# ── LaBSE 模型加载（首次使用需下载 ~1.8GB）───────────────────

_MODEL = None


def _get_model():
    """懒加载 LaBSE 模型"""
    global _MODEL
    if _MODEL is None:
        try:
            from sentence_transformers import SentenceTransformer
            print('加载 LaBSE 模型...（首次使用需下载 ~1.8GB，请稍候）', file=sys.stderr)
            _MODEL = SentenceTransformer('sentence-transformers/LaBSE')
            print('模型加载完成', file=sys.stderr)
        except ImportError:
            print('错误：需要安装 sentence-transformers', file=sys.stderr)
            print('运行: pip install sentence-transformers', file=sys.stderr)
            sys.exit(1)
        except Exception as e:
            print(f'错误：模型加载失败: {e}', file=sys.stderr)
            print('可以手动下载模型到 ~/.cache/huggingface/ 后重试', file=sys.stderr)
            sys.exit(1)
    return _MODEL


# ── 语料库管理 ────────────────────────────────────────────────

def build_corpus_index(corpus_dir: str) -> list[dict]:
    """
    从历史翻译案件目录构建索引。
    
    预期目录结构：
      corpus_dir/
        case_001/
          原文.txt （日文）
          译文.txt （中文）
        case_002/
          ...
    
    返回：[
      {
        'case_id': 'case_001',
        'ja_sentences': ['原文句1', '原文句2', ...],
        'zh_sentences': ['译文句1', '译文句2', ...],
        'ja_text': '原文全文',
        'zh_text': '译文全文',
      }
    ]
    """
    corpus_path = Path(corpus_dir)
    if not corpus_path.exists():
        print(f'错误：语料库目录不存在: {corpus_dir}', file=sys.stderr)
        sys.exit(2)
        return []
    
    index = []
    
    for case_dir in sorted(corpus_path.iterdir()):
        if not case_dir.is_dir():
            continue
        
        ja_files = list(case_dir.glob('原文*')) + list(case_dir.glob('*原文*')) + \
                   list(case_dir.glob('*.ja.txt')) + list(case_dir.glob('*日文*'))
        zh_files = list(case_dir.glob('译文*')) + list(case_dir.glob('*译文*')) + \
                   list(case_dir.glob('*.zh.txt')) + list(case_dir.glob('*中文*'))
        
        ja_path = ja_files[0] if ja_files else None
        zh_path = zh_files[0] if zh_files else None
        
        if not ja_path or not zh_path:
            continue
        
        try:
            ja_text = ja_path.read_text(encoding='utf-8')
            zh_text = zh_path.read_text(encoding='utf-8')
        except Exception:
            continue
        
        if not ja_text.strip() or not zh_text.strip():
            continue
        
        # 简单分句
        ja_sentences = _split_sentences_ja(ja_text)
        zh_sentences = _split_sentences_zh(zh_text)
        
        index.append({
            'case_id': case_dir.name,
            'ja_sentences': ja_sentences,
            'zh_sentences': zh_sentences,
            'ja_text': ja_text,
            'zh_text': zh_text,
        })
    
    print(f'语料库索引: {len(index)} 个案件', file=sys.stderr)
    total_sentences = sum(len(c['ja_sentences']) for c in index)
    print(f'总计 {total_sentences} 对日/中句子', file=sys.stderr)
    
    return index


def _split_sentences_ja(text: str) -> list[str]:
    """日文分句"""
    # 按句号、换行、段落标记分句
    sentences = re.split(r'[。\n]|(?:【\d+】)', text)
    sentences = [s.strip() for s in sentences if s.strip() and len(s.strip()) > 5]
    return sentences


def _split_sentences_zh(text: str) -> list[str]:
    """中文分句"""
    sentences = re.split(r'[。！？\n]', text)
    sentences = [s.strip() for s in sentences if s.strip() and len(s.strip()) > 5]
    return sentences


# ── LaBSE 语义对齐 ────────────────────────────────────────────

def encode_sentences(sentences: list[str], show_progress: bool = True) -> list:
    """用 LaBSE 编码句子列表"""
    model = _get_model()
    
    if show_progress and len(sentences) > 100:
        print(f'编码 {len(sentences)} 个句子...', file=sys.stderr)
    
    embeddings = model.encode(sentences, show_progress_bar=show_progress and len(sentences) > 500)
    return embeddings


def cosine_similarity(vec1, vec2) -> float:
    """余弦相似度"""
    import numpy as np
    dot = np.dot(vec1, vec2)
    norm1 = np.linalg.norm(vec1)
    norm2 = np.linalg.norm(vec2)
    if norm1 == 0 or norm2 == 0:
        return 0.0
    return float(dot / (norm1 * norm2))


def find_most_similar_sentence(query_sentence: str, corpus_ja_sentences: list[str],
                                corpus_embeddings: list,
                                top_k: int = 5) -> list[tuple[str, float, int]]:
    """
    找到与查询句最相似的语料库日文句子。
    
    返回：[(匹配句子, 相似度, 语料库索引), ...]
    """
    
    query_emb = encode_sentences([query_sentence], show_progress=False)[0]
    
    similarities = []
    for i, emb in enumerate(corpus_embeddings):
        sim = cosine_similarity(query_emb, emb)
        similarities.append((corpus_ja_sentences[i], sim, i))
    
    similarities.sort(key=lambda x: -x[1])
    return similarities[:top_k]


def extract_term_translation(ja_term: str, ja_context_sentence: str,
                              zh_context_sentence: str) -> Optional[str]:
    """
    尝试从上下文句对中提取术语的对应译法。
    
    简单策略：
    1. 在日文句中定位术语的位置
    2. 在中文句中对应位置附近寻找名词/名词短语
    3. 如果有术语表参考，优先匹配已知译法
    """
    # 在日文句中找术语位置
    term_pos = ja_context_sentence.find(ja_term)
    if term_pos == -1:
        return None
    
    # 计算术语在日文句中的相对位置
    ja_len = len(ja_context_sentence)
    if ja_len == 0:
        return None
    
    relative_pos = term_pos / ja_len
    
    # 在中文句中对应位置提取候选
    zh_len = len(zh_context_sentence)
    estimated_pos = int(relative_pos * zh_len)
    
    # 在估计位置附近寻找连续的中文字符串（移位 ±20 字符）
    search_start = max(0, estimated_pos - 20)
    search_end = min(zh_len, estimated_pos + 30)
    search_region = zh_context_sentence[search_start:search_end]
    
    # 简单的中文术语提取：连续汉字/字母 2-8 字
    cn_terms = re.findall(r'[\u4e00-\u9fffA-Za-z0-9]{2,8}', search_region)
    
    if not cn_terms:
        return None
    
    # 返回最长的候选（最可能是术语）
    return sorted(cn_terms, key=len, reverse=True)[0]


def recommend_translations(terms: list[str], corpus_index: list[dict],
                            source_sentences: dict = None,
                            top_k: int = 3, min_similarity: float = 0.5) -> list[dict]:
    """
    为术语列表推荐译法。
    
    参数：
      terms: 需要翻译的日文术语列表
      corpus_index: 语料库索引
      source_sentences: {term: [包含该术语的原文句, ...]}  可选上下文
      top_k: 返回前 N 个最相似匹配
      min_similarity: 最低相似度阈值
    
    返回：[{
      'ja_term': '日文术语',
      'recommended_zh': '推荐中文译法',
      'candidates': ['候选译法1', '候选译法2', ...],
      'source_case': '来源案件',
      'confidence': 0.85,
    }, ...]
    """
    
    model = _get_model()
    
    # 构建语料库的全量句子索引
    all_ja_sentences = []
    sentence_to_case = []  # 句子 → 案件 ID
    sentence_to_zh = []     # 句子 → 对应中文句
    
    for case in corpus_index:
        ja_sents = case['ja_sentences']
        zh_sents = case['zh_sentences']
        case_id = case['case_id']
        
        # 取最小长度对齐
        n = min(len(ja_sents), len(zh_sents))
        for i in range(n):
            all_ja_sentences.append(ja_sents[i])
            sentence_to_case.append(case_id)
            sentence_to_zh.append(zh_sents[i])
    
    if not all_ja_sentences:
        print('警告：语料库中没有有效的句对', file=sys.stderr)
        return []
    
    print(f'编码语料库中 {len(all_ja_sentences)} 个日文句子...', file=sys.stderr)
    corpus_embeddings = model.encode(all_ja_sentences, show_progress_bar=True)
    
    results = []
    
    for term in terms:
        # 构建查询句：如果提供了上下文，使用包含术语的原文句
        query_sentences = []
        if source_sentences and term in source_sentences:
            query_sentences = source_sentences[term]
        
        if not query_sentences:
            # 没有上下文，用术语本身（但效果会差）
            query_sentences = [term]
        
        # 对每个查询句找最相似的语料库句
        all_candidates = []  # [(候选译法, 相似度), ...]
        
        for qs in query_sentences[:3]:  # 最多用 3 个上下文句
            matches = find_most_similar_sentence(qs, all_ja_sentences, 
                                                  corpus_embeddings, top_k=top_k)
            
            for matched_ja, similarity, idx in matches:
                if similarity < min_similarity:
                    continue
                
                zh_sent = sentence_to_zh[idx]
                case_id = sentence_to_case[idx]
                
                # 从匹配句对中提取术语译法
                translation = extract_term_translation(term, matched_ja, zh_sent)
                
                if translation:
                    all_candidates.append((translation, similarity, case_id, matched_ja, zh_sent))
        
        # 投票：相同译法的相似度累加
        vote_counter = defaultdict(float)
        vote_details = defaultdict(list)
        
        for trans, sim, case_id, ja_sent, zh_sent in all_candidates:
            vote_counter[trans] += sim
            vote_details[trans].append({
                'similarity': round(sim, 4),
                'case': case_id,
                'ja_context': ja_sent[:80],
                'zh_context': zh_sent[:80],
            })
        
        if not vote_counter:
            results.append({
                'ja_term': term,
                'recommended_zh': '',
                'candidates': [],
                'source_case': '',
                'confidence': 0.0,
                'vote_count': 0,          # v4.2.7：缺此键 → 写 CSV 时 KeyError，一条都存不下
                'vote_details': [],
            })
            continue
        
        # 取投票得分最高的译法
        best_zh = max(vote_counter, key=vote_counter.get)
        best_score = vote_counter[best_zh]
        
        # 归一化置信度
        total_score = sum(vote_counter.values())
        confidence = round(best_score / total_score, 4) if total_score > 0 else 0.0
        
        # 候选列表
        candidates = sorted(vote_counter.keys(), key=lambda k: -vote_counter[k])
        
        results.append({
            'ja_term': term,
            'recommended_zh': best_zh,
            'candidates': candidates[:5],
            'source_case': vote_details[best_zh][0]['case'] if vote_details.get(best_zh) else '',
            'confidence': confidence,
            'vote_count': len(all_candidates),
            'vote_details': vote_details.get(best_zh, [])[:3],
        })
        
        if confidence > 0:
            print(f'  {term} → {best_zh}（置信度 {confidence:.2f}）', file=sys.stderr)
    
    return results


def load_terms_from_csv(csv_path: str) -> list[str]:
    """从 CSV 加载术语列表"""
    path = Path(csv_path)
    if not path.exists():
        print(f'错误：找不到文件 {csv_path}', file=sys.stderr)
        return []
    
    terms = []
    with open(path, encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        for row in reader:
            term = row.get('original', '').strip()
            if term:
                terms.append(term)
    
    return terms


def write_recommendations(results: list[dict], output_path: str):
    """写出推荐结果 CSV"""
    with open(output_path, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=[
            'ja_term', 'recommended_zh', 'confidence', 'vote_count',
            'alternatives', 'source_case'
        ])
        writer.writeheader()
        
        for r in results:
            writer.writerow({
                'ja_term': r['ja_term'],
                'recommended_zh': r['recommended_zh'],
                'confidence': r['confidence'],
                'vote_count': r.get('vote_count', 0),
                'alternatives': '|'.join(r['candidates'][1:4]) if len(r['candidates']) > 1 else '',
                'source_case': r['source_case'],
            })
    
    # 统计
    recommended = sum(1 for r in results if r['recommended_zh'])
    high_conf = sum(1 for r in results if r['confidence'] >= 0.7)
    mid_conf = sum(1 for r in results if 0.4 <= r['confidence'] < 0.7)
    low_conf = sum(1 for r in results if r['confidence'] < 0.4 and r['recommended_zh'])
    no_match = sum(1 for r in results if not r['recommended_zh'])
    
    print(f'\n✓ 译法推荐结果: {output_path}')
    print(f'  已推荐: {recommended} 条（高信度 {high_conf} / 中信度 {mid_conf} / 低信度 {low_conf}）')
    print(f'  未找到匹配: {no_match} 条')


def main():
    parser = argparse.ArgumentParser(
        description='LaBSE 跨语言术语译法自动推荐',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例：
  # 从 CSV 加载术语列表并推荐译法
  python3 align_terms_labse.py new_terms.csv \\
      --corpus-dir ~/Desktop/NTD/已翻译案件/ \\
      -o recommendations.csv
  
  # 从候选术语 CSV 直接推荐
  python3 align_terms_labse.py --from-candidates candidates.csv \\
      --corpus-dir ~/Desktop/NTD/已翻译案件/ \\
      -o recommendations.csv
  
  # 只返回最可能的译法
  python3 align_terms_labse.py new_terms.csv \\
      --corpus-dir ~/Desktop/NTD/ \\
      --top-k 1 -o best.csv
"""
    )
    parser.add_argument('terms_csv', nargs='?', default=None,
                        help='术语列表 CSV（original 列）')
    parser.add_argument('--from-candidates', default=None,
                        help='从提取的候选 CSV 加载术语')
    parser.add_argument('--corpus-dir', required=True,
                        help='历史翻译案件目录')
    parser.add_argument('-o', '--output', default='recommendations.csv',
                        help='输出 CSV 路径')
    parser.add_argument('--top-k', type=int, default=3,
                        help='返回前 N 个最相似匹配（默认 3）')
    parser.add_argument('--min-similarity', type=float, default=0.5,
                        help='最低句子相似度阈值（默认 0.5）')
    parser.add_argument('--source-text', default=None,
                        help='新案日的原文文件，用于提取术语上下文')
    args = parser.parse_args()
    
    # 加载术语
    terms = []
    if args.from_candidates:
        terms = load_terms_from_csv(args.from_candidates)
    elif args.terms_csv:
        terms = load_terms_from_csv(args.terms_csv)
    else:
        print('错误：需要提供术语 CSV 或 --from-candidates', file=sys.stderr)
        sys.exit(1)
    
    if not terms:
        print('错误：未找到任何术语', file=sys.stderr)
        sys.exit(1)
    
    print(f'待推荐术语: {len(terms)} 条')
    
    # 提取术语的原文上下文（如果有）
    source_sentences = {}
    if args.source_text:
        src_path = Path(args.source_text)
        if src_path.exists():
            src_text = src_path.read_text(encoding='utf-8')
            src_sentences = _split_sentences_ja(src_text)
            
            for term in terms:
                contexts = [s for s in src_sentences if term in s]
                if contexts:
                    source_sentences[term] = contexts
    
    # 构建语料库索引
    corpus_index = build_corpus_index(args.corpus_dir)
    
    if not corpus_index:
        print('错误：语料库为空或没有有效的句对', file=sys.stderr)
        sys.exit(1)
    
    # 推荐译法
    print(f'\n开始推荐...', file=sys.stderr)
    results = recommend_translations(
        terms, corpus_index, source_sentences,
        top_k=args.top_k, min_similarity=args.min_similarity
    )
    
    # 输出
    write_recommendations(results, args.output)


if __name__ == '__main__':
    main()
