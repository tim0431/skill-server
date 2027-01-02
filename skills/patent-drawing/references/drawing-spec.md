# 专利附图绘制与选图规范

## 一、国知局合规硬标准（实施细则第21条）

1. **纯黑白线条**：纯黑线（`#000000`）配纯白底（`#ffffff`），严禁彩色、灰底、渐变、阴影、三维效果、图标、Logo、水印。
2. **图内不印图号与标题**：图号（“图1”、“图2”）放在文档中图片正下方；图名写在“附图说明”里，绝不画进图片里。
3. **文字简练**：框内只留必需的中文技术术语或步骤简述（动宾短语，建议 ≤ 15 字），不写大段解释。
4. **标号严格一致**：图中出现的每个数字标号（`ref`）和步骤号（如 `S101`）必须在说明书正文里出现；同一部件在所有附图中保持同一标号。
5. **缩放可读**：缩放到 A4 版面（15cm × 20cm）后字高 ≥ 2.2mm，缩小到 2/3 仍清晰可辨；主体占画布宽高 ≥ 80%。

---

## 二、五类图型选用指南

| 图型 (`type`) | 适用场景 | 典型内容 |
|---|---|---|
| `flowchart` | 方法类专利主流程 / 子流程 | 步骤 `S101…`、判断框（`decision`）、失败回退/迭代环 |
| `block` | 数据流图、装置结构图、电子设备图 | 模块框 + 双向箭头 + 外框 `container`（如装置 300、模块 301–305、处理器 401/存储器 402） |
| `layered` | 分层系统架构图 | 多个虚线分层框（`groups`，如表示层/业务层/数据层）+ 层内模块 + 跨层连线 |
| `sequence` | 多端/多服务交互时序图 | 顶部参与者 + 虚线生命线 + 实线请求/虚线返回 + `alt`/`loop`/`opt` 条件与循环块 |
| `state` | 状态机 / 生命周期转换图 | 起始黑点（`start`）、终止双圈（`end`）、圆角状态框 + 触发事件连线 |

### 防拥挤拆分阈值
- 单图节点 ≤ 15 个（超过则拆为“主图 + 子图”）；
- 单节点文字 ≤ 15 字（约 18 字符宽）；
- 流程图纵向 ≤ 5–6 层，单判断分支 ≤ 4 个；
- 时序图参与者 ≤ 6 个。

---

## 三、结构化 JSON 输入格式

顶层为一个 JSON 对象，包含 `drawings` 数组：

```json
{
  "drawings": [
    {
      "figure_no": 1,
      "title": "本发明实施例提供的数据处理方法的流程示意图",
      "type": "flowchart",
      "nodes": [
        {"id": "S101", "label": "S101 获取原始数据"},
        {"id": "S102", "label": "S102 校验格式是否通过", "shape": "decision"},
        {"id": "S103", "label": "S103 提取关键特征"}
      ],
      "edges": [
        {"from": "S101", "to": "S102"},
        {"from": "S102", "to": "S101", "label": "否"},
        {"from": "S102", "to": "S103", "label": "是"}
      ]
    },
    {
      "figure_no": 2,
      "title": "本发明实施例提供的分层系统架构示意图",
      "type": "layered",
      "groups": [
        {"id": "g1", "label": "接入层", "ref": "100"},
        {"id": "g2", "label": "业务处理层", "ref": "200"}
      ],
      "nodes": [
        {"id": "n1", "label": "终端请求入口", "group": "g1", "ref": "101"},
        {"id": "n2", "label": "规则校验引擎", "group": "g2", "ref": "201"},
        {"id": "n3", "label": "结果聚合模块", "group": "g2", "ref": "202"}
      ],
      "edges": [
        {"from": "n1", "to": "n2"},
        {"from": "n2", "to": "n3"}
      ]
    },
    {
      "figure_no": 3,
      "title": "本发明实施例提供的多端认证交互时序图",
      "type": "sequence",
      "participants": [
        {"id": "U", "label": "客户端", "ref": "10"},
        {"id": "G", "label": "网关服务", "ref": "20"},
        {"id": "A", "label": "认证中心", "ref": "30"}
      ],
      "messages": [
        {"from": "U", "to": "G", "label": "发送登录凭证"},
        {"from": "G", "to": "A", "label": "转发鉴权请求"},
        {"kind": "alt", "label": "校验通过"},
        {"from": "A", "to": "A", "label": "签发访问令牌"},
        {"from": "A", "to": "G", "label": "返回令牌", "dashed": true},
        {"kind": "else", "label": "校验失败"},
        {"from": "A", "to": "G", "label": "返回错误码", "dashed": true},
        {"kind": "end"}
      ]
    },
    {
      "figure_no": 4,
      "title": "本发明实施例提供的任务状态转换示意图",
      "type": "state",
      "nodes": [
        {"id": "st0", "shape": "start"},
        {"id": "st1", "label": "待调度"},
        {"id": "st2", "label": "执行中"},
        {"id": "st3", "label": "已完成"},
        {"id": "st4", "shape": "end"}
      ],
      "edges": [
        {"from": "st0", "to": "st1", "label": "创建任务"},
        {"from": "st1", "to": "st2", "label": "分配资源"},
        {"from": "st2", "to": "st1", "label": "超时重试"},
        {"from": "st2", "to": "st3", "label": "执行成功"},
        {"from": "st3", "to": "st4"}
      ]
    },
    {
      "figure_no": 5,
      "title": "本发明实施例提供的数据处理装置的结构示意图",
      "type": "block",
      "container": {"ref": "300"},
      "nodes": [
        {"id": "m1", "label": "数据获取模块", "ref": "301"},
        {"id": "m2", "label": "格式校验模块", "ref": "302"},
        {"id": "m3", "label": "特征提取模块", "ref": "303"}
      ],
      "edges": [
        {"from": "m1", "to": "m2"},
        {"from": "m2", "to": "m3"}
      ]
    }
  ]
}
```

### 字段速查
- `node.shape`：`process`（默认矩形）、`decision`（菱形判断框）、`terminal`（胶囊圆角起止框）、`rounded`（普通圆角框，`state` 图默认）、`start`（实心黑点）、`end`（双圈终止点）。
- `edge.both`：`true` 表示双向箭头；`edge.dashed`：`true` 表示虚线箭头。
- `container`：`{"ref": "300", "label": "可选外框标题"}`，用于 `block` 装置图。
