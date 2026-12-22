# Honkai: Star Rail — 本地智能配队引擎全量技术方案（March7thAssistant + StarRailRes 深度对齐版）

**Version:** 1.3.0  
**Last Updated:** 2026-12-21  
**Target Repo:** `moesnow/March7thAssistant`（本地目录：`/Users/qisheng/project/xingqiong`，分支：`feat/smart-team-builder`）  
**Local Reference Dataset:** `.local_data/StarRailRes`（v4.7.0 稀疏克隆，已加入 `.git/info/exclude`，仅作本地离线数据导入源，**严禁提交入库**）

---

## 1. 全量仓库与数据源核查结论

本方案基于对 `March7thAssistant` 仓库核心源码与 `.local_data/StarRailRes`（v4.7.0）交叉核对后的真实结果制定：

### 1.1 March7thAssistant 源码核查（5 项硬对齐约束）
1. **挑战队伍配置带秘技次数**：`forgottenhall_team1/2/3`、`purefiction_team1/2/3`、`apocalyptic_team1/2/3` 均为 `List[List[str | int]]`，例如 `[["Asta", -1], ["JingYuan", 1], ["Tingyun", 2], ["Huohuo", 1]]`；`technique` 合法值严格限定为 `(-1, 0, 1, 2)`，且每队最多 1 名 `-1`（`StellarChallenge.validate_teams()` 强校验）。
2. **角色表与头像模板 1:1 严格一致**：`assets/config/character_names.json` 与 `assets/images/share/character/*.png` 均为 **107 条**且完全一一对应（差集为空）。`CharacterList._path(name)` 直接用英文键名加载头像模板，任何不存在对应 `.png` 的角色 ID 都会触发 `SelectionError`。
3. **`tasks/character_export/` 导出格式可直接复用**：导出路径为 `utils.paths.characters_path()`（`schema_version: 1`），字段含 `name`（**中文名**）、`is_trailblazer`、`path`（中文命途）、`element`（中文属性）、`level`、`max_level`、`eidolon`、`light_cone`、`skills`、`relics`、`warnings`。
4. **常规 2 队与星启 3 队并行**：`ChallengeManager`（`tasks/challenge/__init__.py`）在 `forgottenhall` / `purefiction` / `apocalyptic` 下均支持常规 2 队和星启 3 队（且 `StellarChallenge.validate_teams()` 校验跨队无重复角色、每队 1~4 人、每队最多 1 个 `-1`）。
5. **无现成关卡弱点 OCR**：`memoryofchaos.py` / `purefiction.py` / `apocalyptic.py` 目前只识别层数与星数。第一期明确边界为**离线计算 + `characters.json` 读取 + 标准 `*_team1/2/3` 配置输出**，不侵入游戏内弱点 OCR。

### 1.2 StarRailRes v4.7.0 交叉核查（4 项数据陷阱与对策）
`StarRailRes/index_min/{cn,en}/characters.json` 共收录 **99 条**角色记录（含开拓者各形态），与 `character_names.json`（107 条）逐一比对后发现以下必须处理的映射差异：

1. **内部命途代号映射（极易踩坑）**：`StarRailRes` 的 `path` 字段是米哈游内部代号而非展示名，导入脚本必须严格转换：
   | `StarRailRes` `path` | 引擎标准 `Path` | 中文命途 | 默认推断定位（无手工覆盖时） |
   | --- | --- | --- | --- |
   | `Warrior` | `Destruction` | 毁灭 | `HYPERCARRY_DPS` |
   | `Rogue` | `Hunt` | 巡猎 | `HYPERCARRY_DPS` |
   | `Mage` | `Erudition` | 智识 | `HYPERCARRY_DPS` |
   | `Shaman` | `Harmony` | 同谐 | `BUFFER` |
   | `Warlock` | `Nihility` | 虚无 | `DEBUFFER` |
   | `Knight` | `Preservation` | 存护 | `SUSTAIN` |
   | `Priest` | `Abundance` | 丰饶 | `SUSTAIN` |
   | `Memory` | `Remembrance` | 记忆 | `SUB_DPS` |
   | `Elation` | `Elation` | 欢愉 | `SUB_DPS` |
2. **属性名差异**：`StarRailRes` 中雷属性写为 **`Thunder`**，必须统一映射为引擎标准 **`Lightning`**。另外 `max_sp` 是终结技能量上限（如 120），**不是**战技点产耗 `sp_delta`。
3. **27 条未直接中文精确命中的分类处理**：
   - **10 条开拓者形态**（`Caelum*` / `Stelle*`）：`StarRailRes` 中 `name` 为 `{NICKNAME}`，需按 `path` + 性别 ID（奇/偶）显式绑定，并统一归入 `exclusivity_group = "trailblazer"`。
   - **2 条三月七形态**（`March7th` / `March7thImaginary`）：`StarRailRes` 中均叫 `"三月七"`，按 `path`（`Knight` vs `Rogue`）区分，统一归入 `exclusivity_group = "march7th"`。
   - **中点符号差异**（`·` U+00B7 vs `•` U+2022）：如 `阮·梅`、`丹恒·饮月`、`丹恒·腾荒`、`千冶·刃`、`姬子·启行`，匹配前需统一规范化中点字符。
   - **10 条皮肤键名（纯别名，不作为独立角色入库）**：`FireflySpringMissive`、`RuanMeiPlumblossomLetter`、`March7thNascentSpring`、`CastoriceGossamerFlutter`、`HyacineWarmCottonSkies`、`SparxieCandyCoatedWaves`、`EvanesciaLunarBlossoming`、`RobinSummeretto`、`AventurineWaveflair`、`AeonAhaStarLotto`，全部写入对应基础角色的 `aliases` 字段。
   - **版本差角色兜底**：若 `character_names.json` 中存在新于 `StarRailRes v4.7.0` 的角色，允许在手工配置层补齐其属性/命途，确保 `character_names.json` 的 **97 个基础角色 100% 覆盖**。
4. **开源协议隔离**：`StarRailRes` 为 **AGPL-3.0**，`March7thAssistant` 为 **GPL-3.0**。`.local_data/StarRailRes` 仅在本地作为离线导入源，不提交到 Git 仓库；`tools/sync_team_catalog.py` 仅提取客观事实字段（`element`、`path`、`rarity`、`name_zh`、`name_en`）并与手工配队策略层合并生成 `assets/config/team_builder_catalog.json`。

---

## 2. 目录与模块架构

| 路径 | 职责 |
| --- | --- |
| `module/team_builder/__init__.py` | 对外导出核心模型、引擎、求解器与适配器 |
| `module/team_builder/models.py` | 枚举、`CharacterSpec`、`RosterEntry`、`EncounterConfig`、`TeamRecommendation`、`MultiNodeRecommendation` |
| `module/team_builder/catalog.py` | 加载 `assets/config/team_builder_catalog.json` + `assets/config/character_names.json`，实现英文/中文/皮肤/中点归一化反查、开拓者与三月七映射及头像模板存在性校验 |
| `module/team_builder/scoring.py` | 5 维加权评分（练度、协同、弱点、SP 经济、模式契合）与可读协同解释 |
| `module/team_builder/engine.py` | 硬约束校验、小卡池精确求解 / 大卡池分桶 Beam Search 剪枝、多样性去重 |
| `module/team_builder/solver.py` | 多节点互斥求解器 `DisjointTeamSolver.solve_nodes()`（支持 2 节点常规与 3 节点星启，Branch-and-Bound + 无解诊断） |
| `module/team_builder/adapter.py` | ① 解析 `tasks/character_export` 导出的中文 `characters.json`；② 输出兼容 `tasks/challenge/` 和 `StellarChallenge.validate_teams()` 的 `[[name, technique_count], ...]` 配置；③ 失败安全降级 |
| `module/team_builder/__main__.py` | 本地 CLI 入口（`uv run python -m module.team_builder`），支持 `--demo`、`--roster`、`--mode`、`--nodes`、`--weaknesses` 与配置片段输出 |
| `assets/config/team_builder_catalog.json` | 全量基础角色元数据（覆盖 `character_names.json` 全部 97 个基础角色 + 10 个皮肤别名；主流 30+ 角色具备精细体系标签、SP 产耗与协同搭档，其余角色具备由 `StarRailRes` 导入的准确属性/命途/稀有度及合理默认值） |
| `tools/sync_team_catalog.py` | 从 `.local_data/StarRailRes/index_min/{cn,en}/characters.json` 增量同步事实字段 + `--validate` 全量校验（schema、ID 100% 对齐 `character_names.json`、头像 `.png` 存在性） |
| `tests/test_module/test_team_builder.py` | `TC-01` ~ `TC-12` 完整单元测试与 50 角色性能基准 |

---

## 3. 5 维加权评分模型与硬约束

对于候选队伍 $T = \{c_1, c_2, c_3, c_4\}$ 与关卡 $E$（模式 $M \in \{\text{MOC}, \text{PF}, \text{AS}\}$），综合得分 $S(T, E) \in [0, 100]$：

$$
S(T, E) = w_{\text{inv}} S_{\text{inv}}(T) + w_{\text{syn}} S_{\text{syn}}(T) + w_{\text{elem}} S_{\text{elem}}(T, E) + w_{\text{sp}} S_{\text{sp}}(T) + w_{\text{mode}} S_{\text{mode}}(T, M)
$$

### 3.1 模式权重矩阵
| 维度 | 符号 | MoC | PF | AS |
| --- | --- | --- | --- | --- |
| 练度与基础强度 | $w_{\text{inv}}$ | 0.20 | 0.15 | 0.20 |
| 体系协同图谱 | $w_{\text{syn}}$ | 0.30 | 0.25 | 0.25 |
| 弱点与削韧匹配 | $w_{\text{elem}}$ | 0.20 | 0.15 | 0.25 |
| 战技点（SP）经济 | $w_{\text{sp}}$ | 0.15 | 0.15 | 0.10 |
| 模式机制契合度 | $w_{\text{mode}}$ | 0.15 | 0.30 | 0.20 |

### 3.2 子分项公式
1. **练度分 $S_{\text{inv}}(T)$**：
   $$I(c) = 100 \times \left(0.35 \frac{\min(\text{level}, 80)}{80} + 0.35 \cdot \text{traceRatio} + 0.15 \min\left(1, \frac{\text{eidolon}}{2}\right) + 0.15 \cdot \text{lcScore}\right)$$
   按定位加权平均：`HYPERCARRY_DPS` 1.4、`SUSTAIN` 0.8、其余 1.0。解析 `characters.json` 时按 `skills` 等级归一化估算 `trace_ratio`，按 `light_cone` 装备情况估算 `lc_score`（缺失回退 `0.8`）。
2. **协同分 $S_{\text{syn}}(T)$**：基础分 `20`，截断至 `[0, 100]`：
   - 显式搭档对（`synergy_partners` 命中）：每对 `+12`；
   - 标签规则（每条每队计一次）：
     - `BREAK_DPS` + `SUPER_BREAK_ENABLER`: `+30`
     - `BREAK_DPS` + `BREAK_SUPPORT`: `+25`
     - `FUA_DPS` + `FUA_BUFFER`: `+28`
     - `FUA_DPS` + `FUA_SUB_DPS`: `+22`
     - `DOT_DPS` + `DOT_DETONATOR`: `+35`
     - `DEBUFF_DPS` + `DEBUFFER`: `+25`
     - `HYPERCARRY_DPS` + `ACTION_ADVANCE`: `+20`
     - `MEMOSPRITE_DPS` + `SUMMON_BUFFER`: `+28`
   - 惩罚项：生存位 `> 1` 每多 1 名 `-15`；主 C `> 1` 且无 `DUAL_DPS_SUPPORT` 每多 1 名 `-12`。
3. **弱点匹配分 $S_{\text{elem}}(T, E)$**：
   - DPS / Sub-DPS 命中弱点或具备 `WEAKNESS_IMPLANT` / `COLORLESS_BREAK`：`min(100, 65 + max(0, matched_count - 1) * 12)`；
   - 否则：`min(25, matched_count * 10)`。
4. **SP 经济分 $S_{\text{sp}}(T)$**：$\text{netSP} = \sum \Delta_{\text{SP}}(c)$：
   - $\text{netSP} \ge 0$：`max(80, 100 - netSP * 5)`（`>= 0.5` 为 `SP-Positive`，其余 `SP-Neutral`）；
   - $\text{netSP} < 0$：`max(0, 100 + netSP * 35)`（`SP-Negative`）。
5. **模式契合分 $S_{\text{mode}}(T, M)$**：全队 `mode_scores[M]` 均值（缺失默认 `70.0`）。

### 3.3 硬约束与搜索剪枝
- **硬约束**：常规 4 人（星启第 3 队允许显式传 `team_size` 1~4）；队员 `id` 与 `exclusivity_group` 均互异；`allow_sustainless=False` 时 `1 <= sustain <= 2`，开启时 `0 <= sustain <= 2`；`locked_ids` 必含、`excluded_ids` 必除，冲突时抛出 `ValueError`。
- **剪枝算法**：`len(pool) <= 18` 精确穷举；`len(pool) > 18` 使用单人先验分分桶（DPS Top-10 / Support Top-10 / Sustain Top-6 + 协同搭档拉回）+ 逐槽 Beam Search（`beam_width=64`）+ 精确终评 + 可选多样性去重。目标：50 角色卡池下单节点 **p95 < 150 ms**。
- **多节点互斥求解（`DisjointTeamSolver`）**：支持 2 节点（常规）和 3 节点（星启），Branch-and-Bound 剪枝，平分优先 `min_node_score` 更高者；初始每节点 Top-20 无解时自动扩到 Top-60 重试一次，仍无解返回空列表与可读诊断原因。目标：50 角色双节点 **p95 < 300 ms**。

---

## 4. 完整 pytest 验收矩阵（`tests/test_module/test_team_builder.py`）

| 用例编号 | 测试场景 | 验收预期 |
| --- | --- | --- |
| `TC-01` | 确定性校验 | 相同输入连续调用 5 次，Top-K 顺序与各项得分完全一致 |
| `TC-02` | 默认生存位硬约束 | `allow_sustainless=False` 时必含 1~2 名 `SUSTAIN`；无生存位卡池返回空列表 |
| `TC-03` | 0 生存位开关 | `allow_sustainless=True` 允许输出 0 生存位队伍 |
| `TC-04` | 锁定与排除约束 | `locked_ids` 必含、`excluded_ids` 必除；交集非空或锁定位互斥冲突抛 `ValueError` |
| `TC-05` | 同人/皮肤互斥与中点归一化 | 同队不可同时含 `CaelumImaginary` 与 `StelleRemembrance`；10 个皮肤 ID 及 `阮·梅`/`阮•梅` 正确归一化 |
| `TC-06` | 协同与惩罚验证 | 经典体系队协同分显著高于混搭；双生存位 `-15`、冲突双主 C `-12` 生效 |
| `TC-07` | SP 经济与评级 | `>= 0.5` 为 `SP-Positive`，`[0, 0.5)` 为 `SP-Neutral`，`< 0` 为 `SP-Negative` 且扣分 |
| `TC-08` | 模式权重切换 | 同一卡池在 `PF` 与 `AS` 下排名按模式权重正确变化 |
| `TC-09` | 双节点 / 三节点互斥求解 | 各节点角色 ID 与 `exclusivity_group` 两两无交集；无解时返回明确诊断提示 |
| `TC-10` | 50 角色性能基准 | 单节点推荐 `< 150 ms`，双节点联合求解 `< 300 ms` |
| `TC-11` | `characters.json` 与挑战编队适配 | 正确解析 `tasks/character_export` 中文导出 JSON（含开拓者/三月七），输出通过 `StellarChallenge.validate_teams()` 规则的 `[[name, technique_count], ...]`（合法值 `-1/0/1/2`，至多 1 个 `-1`）；缺失/损坏输入安全降级不崩溃 |
| `TC-12` | 全量 Catalog 与头像模板校验 | `team_builder_catalog.json` 覆盖全部 97 基础角色 + 10 皮肤别名，全部 ID 与 `character_names.json` 及 `assets/images/share/character/*.png` 100% 校验通过 |
