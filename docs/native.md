# DSH 原生单题试跑 / Native DSH pilot

**实验功能，非订阅登录工具。** 此入口只处理完整仓库中单轮、初始目录只有空 `.gitkeep` 的 `main` 选择题与整数题。复用题面、泄漏检查、任务指纹和判分器；不替代正式多臂实验、保真门禁和统计报告。旧配置无需迁移。不要把原生配置交给 API 流程。

1. 安装根目录 Python 依赖。离线检查：`python bench/native.py config.native.example.json --dry-run`。示例中的镜像、提供方和模型是占位符。
2. 在专用、无个人数据的环境准备下述受信镜像与内部网络。将示例复制到仓库外。`--catalog` 列出运行时提供方、模型和推理档位；`--check` 核对选择，不生成答案。不要传入密钥、挂载用户目录或复制凭据。
3. 仅在有明确配额授权时使用 `--run-one 新目录`。每次一题一次，不自动重试；输出 JSON 和 HTML。缺失数据为 `null` / N/A。缓存命中、并发使用与重置会影响配额，不能把订阅换算成真实 API 费用。

DSH 0.4.0-rc.1 的 headless 不选择桌面会话预设，默认关闭交互凭据与授权服务。仅支持 `headless`；要求专用 Agent 预设时必须停止，不能只换模型、绕过限制或改用付费 API。下文说明隔离边界及尚未验证的部分。

## Scope and compatibility

This is an experimental **one-attempt diagnostic**, not a subscription client or a second scorecard. Existing configurations default to API mode. Native configuration is deliberately rejected by API setup and collection, which can copy credentials, probe endpoints and start billing proxies. Run from the full repository, not a split kit.

```sh
python bench/native.py config.native.example.json --dry-run
```

The offline plan validates the schema and the built-in task, renders the prompt, stages and checks the initial workspace and fingerprints the task. It does not launch Docker or DSH. Copy the example outside Git. Use only non-secret identifiers. `image` is the full local immutable image ID (`sha256:` followed by 64 lowercase hex digits), not a tag. Set `dsh_version` to the exact CLI version. `services` is a list of required **Cordis service IDs**, not npm package names. The image ID pins the profile, DSH and installed plugin files. List a distinctive service for each treatment; this checks availability, not whether a plugin changed the answer. Plugins without an observable service need a separate canary before comparison.

## Isolation contract

Use a dedicated disposable worker with no personal files, host secrets, memory bridges, user profiles or access to private services. Windows hosts need a Linux Docker engine. Use an audited local Docker context and a **dedicated internal** network named `bench-…`; do not connect it to other workloads. Internal networking is not a host firewall. Block access to host services separately. A trusted local inference service may be the only peer. Direct Internet providers cannot be reached on this network. Never weaken the boundary to make login work.

The operator supplies an audited Linux image with `node` and `dsh` on PATH, runnable by UID 1000, and a non-secret `/opt/native.yml` Cordis patch. The patch configures the DSH adapter and any pinned headless services, not a Desktop preset. No secrets, `.env`, saved credentials, writable volumes, routing fallbacks, alternative runners, hidden model calls or privileged plugins in the image. The runner is not a sandbox for malicious plugins. For example, a **local synthetic** OpenAI-compatible peer could be declared as follows (replace limits and IDs with those of your fixture):

```yaml
- id: llm-pi-ai
  config:
    providers:
      fixture:
        displayName: Offline fixture
        api: openai-completions
        baseURL: http://fixture:8080/v1
        defaultInput: [text]
        models:
          - id: local
            name: Local fixture
            input: [text]
            contextWindow: 131072
            maxTokens: 4096
```

This illustrates route metadata only. The peer must support the adapter's request/stream protocol and credential requirements. Do not bake credentials into a layer. Use `docker image inspect --format '{{.Id}}' IMAGE` to obtain the ID. The runner does not build, pull, sign in, install plugins or create networks. It checks host memory, inspects the network and runs a non-root, read-only, capability-dropped container with bounded CPU, memory and processes, private tmpfs work and home directories, no host mounts, no Docker logs and no forwarded API keys. The CLI receives `--permission-mode workspace-write --approval-policy never`. This permission mode alone would **not** isolate host reads.

```sh
python bench/native.py /path/to/native.json --catalog
python bench/native.py /path/to/native.json --check
# Only after separate authorization to consume quota:
python bench/native.py /path/to/native.json --run-one /path/to/new-output
```

Discovery disables the runner and calls DSH `listProviders`, `listModels` and `resolveModelInfo`. Adapters may contact catalog services. Output is provider ID, model ID, then allowed efforts. Pin an explicit effort when offered; omit it for locked models. Catalog presence is **not** proof of authentication. A second fresh container applies `agent-default-model` before the turn. Attempts must match the requested provider/model in request headers and message sources, and the effort in request headers. Unexpected sessions, delegation, invalid terminals or malformed counters fail validation. Title generation, web tools, standard subagent tools, DSH retry and session log upload are disabled. An adapter might still retry internally. One attempt is not necessarily one model request; the runner caps container time at 180 seconds, not tokens. Authentication or rate-limit errors stop the attempt, with no API fallback. Verify cleanup manually if Docker becomes unavailable during interruption.

## Evidence and limits

Only built-in single-turn main `mcq` and `exact_int` tasks with an empty `.gitkeep` workspace are accepted. A bounded regular `ANSWER.txt` (up to 256 bytes) is passed in memory to the original scalar grader; missing or oversized submissions are blank. No tools run on the host on behalf of the model. No raw session, reasoning, stderr, tool content, answer or credential appears in the report. Use a fresh output directory per repetition. The experiment ID includes the task fingerprint, image, CLI pin, settings and runner code hashes. Do not combine different identities as interchangeable repetitions.

- JSON preserves attempt status separately from grading and token coverage. HTML shows N/A for unavailable counters. `step_end.usage` aggregates attempts in DSH; never add message usage again. `reported` means supplied by the DSH adapter, not an independent billing audit. `input_tokens` is **uncached**; prompt = input + cache reads + cache writes only when all are known. Reasoning is part of output. Ratios are event-derived. Optional buckets can be missing even for a successful run. Coverage requires input and output on every step and no partially reported optional bucket. No proxy is expected. Missing usage is not free usage.
- Model time sums step start to assistant message; tool time sums call/result intervals, which may overlap. Wall time includes container launch. TTFT is the observed interval from first step start to the first nonempty text, reasoning or tool argument delta (not the later committed message). Reads count repeated exact `read.file_path` values, not shell accesses. Retry and compaction counts are observed starts. Subscription costs are unavailable. There is no price estimate, quota reset or quota polling.
- This pilot does not populate the API accounting ledger, multi-arm resume, preset-fidelity gates or statistical comparisons. A different preset, plugin stack, provider, runtime, or cache state is a confounder. Do not infer plugin performance from this pilot.

### Subscription boundary (DSH 0.4.0-rc.1)

`@deepseek-ai/dsh-headless/cordis.patch.yml` disables credentials, authorization and DeepSeek account login. The driver has no `--preset` option, creates an agent without joining a Desktop preset roster and rejects adoption of a preset session. `--permission-mode` is unrelated to agent presets. The PI adapter can list a Codex catalog without an authenticated subscription. A clean container has neither Desktop OAuth state nor a verified isolated login path. Antigravity requires its own installed adapter and, for some deployments, a specific pre-turn agent composition. A model-only switch is not equivalent. **Neither subscription has been live-verified or enabled by this pilot.** A future integration needs an authorized isolated credential lifecycle, verified preset composition and a separate quota decision. Do not retry a 429 by changing identity or prompt fingerprints.

### Offline verification

Run `python -m pytest -q tests/test_native.py tests/test_native_usage.py tests/test_native_report.py tests/test_native_headless.py`. The optional last test requires `DSHB_NATIVE_NODE` (absolute runtime path) and `DSHB_NATIVE_CLI` (absolute installed DSH `lib/bin.js`). It uses a temporary home, a synthetic local HTTP fixture and no account. It checks zero generation requests during discovery and exactly one during a single-step fixture. This validates the DSH event contract, not Docker deployment or subscription access.
