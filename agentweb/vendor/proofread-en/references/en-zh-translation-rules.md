# 英文→中文专利翻译校对规则
原文为 English original，译文为中文；schema 中历史 ja/term_ja/ja_count 键保留，不改成 en。
1. src_text/src_quote 与 trans_text 逐字引用，禁止归一、改写后当原文证据。
2. 用户术语表、本申请实际中文用语优先；参考日词库不得替代英文术语或实际译文。
3. 自动候选的释义不等于申请译法；待补充仍必须由 AI.fill 从实际中文连续字符串补全，找不到留空。
4. 普通英文词 ASCII 大小写不敏感，单个全大写缩略词 case 敏感；不把词干子串计为术语。
5. said/the aforementioned 按先行词核查所述/前述；the 不能一律译为所述；合理中文拆句回指不机械判错。
6. comprising/consisting of、at least、one or more、not/unless、wherein、each/any、or/and 及修饰范围逐句核查。
7. 数字、单位、上下标、公式、引用号、附图标记和权项引用关系保持；证据不足须存疑并说明。
8. 13类结构规则逐类检查；脚本候选仅风险提示，不是结论，零候选也不能推定无问题。
9. A1盲审/A2候选核销/M仅中文/B交叉仲裁/B2核证/C独立抽样职责不变；M的src_text为空且不销句号。
10. 真实性、句级和段落coverage、去重、术语补全、单源独立复核、路权重与报告同源全部沿用；缺失如实披露，不许跳过。
