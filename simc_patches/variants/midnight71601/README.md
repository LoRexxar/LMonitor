# 普通节点职业修正

仅在编译上游修订 `5ed15ac26a4bc46af5a8047d27c13142d4461f63` 时使用。Agent 在隔离副本按 LF 依次拼接兼容 0063、[增强萨默认修正](../enhancement125/README.md)和本目录的 `combined.patch`。旧链摘要为 `0b09611b552da70d5a21a54cb8c5cd866874e3d2e12c9ecb9efa4fd4a2b24d00`，本次增量为 `cec7eb80d0b6f00eed819927c133b37a33dc66d1fe4a602c1b151cf338cd1c8f`，完整补丁 SHA256 为 `c4c8e41aedf87353df763e75e9a0a9e91d457137c93ed7838336229dbee84e7a`。

## 九项改动

- [惩戒骑](https://github.com/simulationcraft/simc/issues/12152)同步 Expurgation 的动作和状态目标。[野性德](https://github.com/simulationcraft/simc/issues/12151)让 Unseen Swipe 使用本次选中的目标。两项适用于该修订的正式服与测试服。复现换怪时不要显式指定 Patchwerk，该选项会清空增援事件。
- [元素萨第三赛季](https://github.com/simulationcraft/simc/pull/12147)修正虚空陨石主副目标系数、四件套触发和熔岩爆裂消费条件。保留增强萨的默认时长和可选拟合参数。
- [野性及守护德](https://github.com/simulationcraft/simc/pull/12100)分别处理伤口累计延长上限、超额流血层数结算、月光光束治疗目标，以及 Ravage 命中后再触发敏捷增益。
- [守护德](https://github.com/simulationcraft/simc/pull/12101)仅在野性守护替换路径识别触发式化身替换，并补第三赛季两件套的额外灵魂攻击。未纳入碎片生成和弹道时序改动。

## 维护与回退

更新普通 Agent 后，确认对应后端的 current_version 是上述完整修订，再通过既有维护入口选择节点。心跳下发的 target_revision 应与该修订一致。空闲时即使上游修订未变，补丁摘要变化也会触发重编。核对心跳的实际二进制摘要、补丁摘要、构建和增强开关探测结果。编译产物因平台而异，不能沿用原程序摘要。后端校验器维持原链，历史报告及成绩采用规则不变。

失败时先核对原程序及同代构建标记。需要回退时先停止派发并撤回该增量对应的 Agent 代码，再从同一个 previous 备份目录恢复程序及其 .lmonitor-build.json 标记，核对心跳后恢复派发。单场成绩可独立从方案历史回退。
