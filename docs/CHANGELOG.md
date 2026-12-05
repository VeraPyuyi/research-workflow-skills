# Changelog

## 2026-12-05 — results and task status through job logs

`research-experiment` gains `scripts/log_transport.py` and
`references/batch-scheduler.md` for schedulers where the submitting host cannot
read the job's filesystem. Result files return through the job log and are
written only when complete and matching their SHA-256; task completion is read
from markers the payload prints, not from the scheduler's status. Observed in
a project run: a job was reported as succeeded although its payload had failed
while fetching model weights, a task's output stayed invisible for 27 minutes
behind `tail`, and results could leave the cluster only through logs. The
reference also covers progress lines, mirrored downloads and shared accounts.
Release metadata is not rebuilt in this change.

## 2026-12-02 — string author fields in reference checks

`verify_refs.py` compared the first character of a one-string author field
("Kim, Garg, et al.") as a surname and reported matching titles as
`title_mismatch`; it now splits such fields on "and" and ";" and compares
the first author's surname (#17). Release rebuilt for the changed script.

## 2026-12-01 — cleanup

Removed files nothing reads or links to: `tests/model-collaboration-smoke.json`
(never loaded by the behaviour evaluator), `tests/routing-evidence-20261118.json`
(superseded by the 2026-11-21 snapshot) and `docs/math-rsi-deployment-20261118.md`
(a deployment snapshot of contract 1.5 that no longer describes any
installation). Release receipts, dated validation notes and study records stay
as provenance. The README now names `requirements-ssh.txt`.

## 2026-12-01 — second end-to-end check

Fresh clones of both branches from GitHub ran the README commands, every
script's help and every documented command and flag (51 on magpie, 44 on
codex-native) against the scripts. Fixes:

- `research/STATE.json` `record_paths` was documented but ignored; the records
  check, `lock-evaluator` and the proposition tree now honour it (`brief`,
  `literature`, `protocols`, `evaluator_lock`, `runs`, `claims`,
  `propositions`) and report unknown keys.
- The behaviour evaluator found per-case criteria only at the rubric's top
  level, so the autonomy, goal-paper, math-rsi and research-focus graders
  received every case's criteria; it now also looks under `criteria` and
  `cases`. Four routing cases without an expected skill now say so.
- Lab round L1 re-frozen for these meta-layer changes.

## 2026-12-01 — end-to-end check after the lab and proposition-tree merges

Ran a simulated lab round through every command (prepare, grade, summarize,
compare, extend, compare) and the documented tree example through the records
check, then fixed what the review found:

- The lab's meta lock and digest count only the round's own controls, so
  freezing the next round no longer breaks one in progress; candidates still
  may not touch any round's controls.
- Scenarios that declare no skill use the skills their request names or their
  suite's namesake skill (research-focus cases now follow research-focus)
  before falling back to research-navigate, in selection and in the planned
  tasks alike.
- The M5 score check requires the claim audit to have run with `--final`.
- A claim resting only on cited sources needs no protocol, and from M4 its
  sources must be resolved literature entries; `source_ids` is documented.
- Remnants of the project-embedded optimizer: the shared record list,
  model-routing budget note, the decision helper's optimization budget (new
  `lab-round` state using the lab's own budget) and two autonomy scenarios now
  match the lab design. The shared record list also names the proposition tree.
- Lab round L1 re-frozen for these meta-layer changes.

## 2026-12-01 — proposition tree

An optional [proposition tree](../skills/research-navigate/references/proposition-tree.md)
(`research/propositions.json`) splits the active thesis into intermediate
results until each leaf is one protocol, proof obligation or implementation
task. Before a node is split or attacked, the reuse audit checks this project's
results, earlier projects' claim records and prior work; reuse is recorded as
direct, needs-argument (with a connection child for the gap), model-change,
analogy or none. Node status is derived from the claim record, parents need
their own composition claim, routes carry a falsifier and a budget, and
`propositions.py agenda` lists what to do next. Adapted from the research
program of research-direction-selector (proposition ladder and routes only).
A five-scenario behaviour suite covers resumption, refuted children,
composition and reuse; lab round L1 was re-frozen for it.

## 2026-12-01 — lab statistics and adopted practices

The workflow lab compares rounds with paired statistics and reruns close
results instead of widening a tolerance, supports ablation rounds and targeted
rounds with a periodic full round, and locks its own meta layer so no round can
change how rounds are judged. Practices adopted from Proofline and
research-direction-selector: counted draft deferrals with a final audit, a
scope check for delegated changes, evidence instead of verdicts from workers,
analytic floors for efficiency claims, a cheapest-first verification ladder,
trivial baselines, finding carry-over between review rounds and a SKILL.md line
budget. See [the notes](lab-statistics-20261201.md).

## 2026-11-23 — workflow lab

The optimizer is split into project retrospective events and repository-level
workflow-lab rounds (`scripts/workflow_lab.py`, `skills/research-optimize/references/workflow-lab.md`).
Projects no longer develop, validate or publish workflow changes or spend their
budget on them. Lab round `lab/L1` measures the review fixes; prepared, not run.

## 2026-11-23 — review fixes

See [the review-fix notes](review-fixes-20261123.md). The repository is licensed
under Apache-2.0 ([LICENSE](../LICENSE)). The paper-presentation study data moved
to the `paper-presentation-study-data` branch ([details](paper-presentation-study/DATA.md)).

## Earlier README sections (moved here unchanged)

### Model, quota and configuration notes (Magpie profile)

[模型分工](../skills/research-navigate/references/model-routing.md) 和 [机器可读登记](../skills/research-navigate/references/model-routing.json) 记录免费模型、独立审读、Codex、Cursor、Vertex 及 Jev 决策服务。Jev 使用原生结构化接口，不能替代证明或授权。

- 按实际端点核验身份、能力、额度和数据权限；严格派发不经过混合组猜测，不自动进入未授权付费渠道。
- 全局最多 6 个工作者；已确认共享额度池最多 2 个并发，未知池按 1 个。共享文件由单一整合者修改。
- 免费模型执行实质分支；集中审读按里程碑开展。不可用或政策不允许时记录原因。
- Cursor Grok 4.6 已接入科研组的竞争解释、方案比较和有界工程审读规则，并分配到 13 个阶段（含主线维护）的适用分支；使用 `medium`、Fast 关闭和共享 Cursor 额度池。Composer 档位偏差仍待修复，其余 Grok 版本保留为条件候选。详见 [Cursor 路由修复记录](cursor-routing-validation-20261024.md)。
- 每批派发重新核对订阅额度与在途消耗。混合组不能保证订阅费用封顶；不能把 `max_tokens` 被接受等同于上游硬上限，也不能自动使用未经授权的按量付费。
- Jev/Vertex 额度未核实则跳过真实调用，继续其他已授权任务。详见 [验收报告](release-validation.md)。
- Vertex 只允许使用 **Trial credit for GenAI App Builder** 覆盖的调用。当前未核实赠金适用服务/SKU和余额，全部 Vertex 路由暂缓，Magpie 渠道停用；长文一致性转给 Step，复杂证据整合和独立审读使用现有授权内的 Sol/Astra。普通额度确认不能解除此限制，详见 [赠金路由核验](vertex-credit-validation-20261025.md)。

复制 `config/*.example.json` 为本机私有配置并填写实际位置。模板不提供账户、密钥、真实服务器连接或项目授权。Magpie 凭据只在运行时从用户配置读取，不存入仓库。共享服务器的 CPU、内存和 GPU 按资源预留共享，任务固定编号并可恢复；默认不独占。

[版本接续说明](../skills/research-navigate/references/workflow-updates.md) 解释同版本兼容升级、定制保护、运行中任务固定版本和显式跨版本切换。保存发布验证凭据到本机运行配置，并由项目记录引用。

### Goal recovery and submission privacy

A chat follow-up does not itself reactivate a blocked native Goal. Use
the original host's supported, explicitly authorized resume control. Its writer
lock may persist while the chat is idle; a separate app-server cannot override
it. Preserve the objective and budgets and separately observe an automatic Goal
turn. See the navigator's goal-execution reference.

Before M4/M5 and delivery, research-review inspects submitted sources,
rendered pages, metadata and nested attachments for private paths,
credentials and accidental internal agent material. Use relative paths
or explicit placeholders while retaining scientific AI descriptions and
required disclosures. Automated scans report coverage gaps; human/agent
inspection of rendered and unsupported content remains required.

[Goal/content-audit validation](goal-leakage-validation-20261025.md) distinguishes offline acceptance from pending live recovery.

### MathRSI integration and model readiness (2026-11-18)

The 18 existing skills now share optional mathematical handoffs: exact theorem
imports, connections to actual original inputs, a unique parent return owner,
and bounded probes of the hardest remainder. Returns are consumed once before
new work starts; useful in-flight work and original evidence remain pinned.
Goal completion and M1-M5 checks are unchanged. See
`skills/research-navigate/references/mathematical-work.md` and
`docs/math-rsi-validation-20261118.md` for scope and measured checks.

6.2 Astra/Sol are registered as pending local access. Old admissible models remain
active until the host actually exposes the new IDs and resources are verified.
Benchmark preferences do not grant access or certify mathematics. See
`docs/model-routing-20261118.md`. Updates stay within the project's runtime
profile; no paper is marked delivered merely because a suite was installed.

### 6.2 routing update (2026-11-21)

6.2 Astra and 6.2 Sol are activated for covered subscription work. See [the dated access and validation report](model-activation-20261121.md). Existing projects adopt this compatible update at recovery or handoff; running tasks remain pinned. A successful inference does not prove a fresh subagent spawn or host Goal auto-continuation.
