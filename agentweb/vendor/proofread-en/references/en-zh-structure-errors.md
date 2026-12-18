# 英文→中文13类结构核查
候选仅提示，不是结论；全部类别逐句核查。

## 1. 开放/封闭列举
comprising 开放式；consisting of 封闭式；essentially 的例外边界不可丢。
具体例子：a device comprising A and B → 包括A和B的装置；误作‘仅由A和B组成’会关闭范围。
核查：定位英文主干与中文对应特征，判断候选是否真改变技术含义/范围；给逐字证据，合理差异驳回，无证据存疑。
触发正则：`(?<!\w)(?:comprising|consisting\s+(?:essentially\s+)?of)(?!\w)`；召回不完备，未命中仍需全文核查。

## 2. 最低数量
at least one/至少一个，不是仅一个；保留数量下限。
具体例子：at least two sensors → 至少两个传感器；不能只写‘两个’。
核查：定位英文主干与中文对应特征，判断候选是否真改变技术含义/范围；给逐字证据，合理差异驳回，无证据存疑。
触发正则：`(?<!\w)at\s+least(?:\s+one)?(?!\w)`；召回不完备，未命中仍需全文核查。

## 3. 单复数选择
one or more 可为一个或多个，plurality 不可误成单个。
具体例子：one or more processors → 一个或多个处理器；只写‘多个’排除了一个。
核查：定位英文主干与中文对应特征，判断候选是否真改变技术含义/范围；给逐字证据，合理差异驳回，无证据存疑。
触发正则：`(?<!\w)(?:one\s+or\s+more|a\s+plurality\s+of)(?!\w)`；召回不完备，未命中仍需全文核查。

## 4. 否定范围
not/without 的否定对象及与并列的作用域须回原文判断。
具体例子：the switch is not connected to A or B → 核查not是否同时否定A/B；不能直接推成not A and B。
核查：定位英文主干与中文对应特征，判断候选是否真改变技术含义/范围；给逐字证据，合理差异驳回，无证据存疑。
触发正则：`(?<!\w)(?:not|without|neither|nor|no)(?!\w)`；召回不完备，未命中仍需全文核查。

## 5. 条件例外
unless/except 是条件或例外，不能无条件化；if 与 only if 方向不同。
具体例子：operate unless temperature exceeds T → 除非温度超过T否则操作；不能删掉例外条件。
核查：定位英文主干与中文对应特征，判断候选是否真改变技术含义/范围；给逐字证据，合理差异驳回，无证据存疑。
触发正则：`(?<!\w)(?:unless|except|if|only\s+if|provided\s+that)(?!\w)`；召回不完备，未命中仍需全文核查。

## 6. 限定从句
wherein/which/that 的修饰对象、限定性与结果关系不可移位。
具体例子：a housing with a sensor, wherein the sensor detects heat → 限定的是sensor；不是housing检测。
核查：定位英文主干与中文对应特征，判断候选是否真改变技术含义/范围；给逐字证据，合理差异驳回，无证据存疑。
触发正则：`(?<!\w)(?:wherein|whereby|which|that)(?!\w)`；召回不完备，未命中仍需全文核查。

## 7. 明确回指
said/the aforementioned 回溯实际引入对象；不得预设添加所述。
具体例子：a rotor ... said rotor → 同一已引入转子；the aforementioned rotor不另造新转子。
核查：定位英文主干与中文对应特征，判断候选是否真改变技术含义/范围；给逐字证据，合理差异驳回，无证据存疑。
触发正则：`(?<!\w)(?:said|the\s+aforementioned|aforementioned)(?!\w)`；召回不完备，未命中仍需全文核查。

## 8. 定冠词
the 是定冠词：按上下文区分泛指、已知对象和回指，不能一律译为所述。
具体例子：the device may include a rotor → 按上下文译该装置/装置；没有先行词不能只凭the补‘所述’。
核查：定位英文主干与中文对应特征，判断候选是否真改变技术含义/范围；给逐字证据，合理差异驳回，无证据存疑。
触发正则：`(?<!\w)the(?!\w)`；召回不完备，未命中仍需全文核查。

## 9. 逐一分配
each/every 的分配范围和 respectively 的一一对应不可遗漏。
具体例子：each of A and B has a terminal → A和B各有端子；合译成共同一个端子须警惕。
核查：定位英文主干与中文对应特征，判断候选是否真改变技术含义/范围；给逐字证据，合理差异驳回，无证据存疑。
触发正则：`(?<!\w)(?:each|every|respectively)(?!\w)`；召回不完备，未命中仍需全文核查。

## 10. 任意范围
any/either/both 的任意、任选或二者含义依上下文，不可偷换量词。
具体例子：any one of the modules → 任一模块；不能改成所有模块或固定某一个。
核查：定位英文主干与中文对应特征，判断候选是否真改变技术含义/范围；给逐字证据，合理差异驳回，无证据存疑。
触发正则：`(?<!\w)(?:any|either|both)(?!\w)`；召回不完备，未命中仍需全文核查。

## 11. 逻辑并列
and/or/and/or of lists 检查集合、任选与并存关系；不机械判排他。
具体例子：A or B; A and B; A and/or B → 对照任选、并存、可组合；结合全文不能预设互斥。
核查：定位英文主干与中文对应特征，判断候选是否真改变技术含义/范围；给逐字证据，合理差异驳回，无证据存疑。
触发正则：`(?<!\w)(?:and/or|or|and)(?!\w)`；召回不完备，未命中仍需全文核查。

## 12. 前后置修饰
of/with/by、分词和介词链核查最近名词、主干及多个候选修饰对象。
具体例子：a sensor connected to a controller with a memory → with修饰谁需主干证据；不能只按最近词猜。
核查：定位英文主干与中文对应特征，判断候选是否真改变技术含义/范围；给逐字证据，合理差异驳回，无证据存疑。
触发正则：`(?<!\w)(?:of|with|by|between|from|to|adjacent\s+to)(?!\w)`；召回不完备，未命中仍需全文核查。

## 13. 功能程度时序
configured to 的功能限定、about/substantially 的程度、before/after/while 的时序不可强化弱化。
具体例子：configured to measure before heating → 被配置为在加热前测量；不是必须先加热后测量。
核查：定位英文主干与中文对应特征，判断候选是否真改变技术含义/范围；给逐字证据，合理差异驳回，无证据存疑。
触发正则：`(?<!\w)(?:configured\s+to|adapted\s+to|capable\s+of|substantially|about|before|after|while)(?!\w)`；召回不完备，未命中仍需全文核查。