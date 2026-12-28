// Cordis observer for a dedicated headless profile. Never serialize config,
// messages, paths, or errors. Discovery runs with headless-runner disabled.
exports.name = 'bench-native-probe'
exports.inject = ['llm', 'agentDefaultModel']
exports.apply = (ctx, config) => {
  const emit = data => process.stdout.write(JSON.stringify(data) + '\n')
  if (config.catalog) {
    const exit = ctx.get('appExit')
    async function discover() {
      await ctx.get('loader').await()
      if (config.services?.some(id => ctx.get(id) == null)) return exit(1)
      const llm = ctx.get('llm')
      const routes = []
      for (const { id: provider } of llm.listProviders()) {
        if (config.provider && provider !== config.provider) continue
        for (const { id: model } of await llm.listModels(provider)) {
          const info = await llm.resolveModelInfo(provider, model)
          const efforts = info.reasoning?.efforts.map(item => item.id) ?? []
          routes.push({ provider, model, efforts })
        }
      }
      emit({ type: 'catalog', routes })
      exit(0)
    }
    void discover().catch(() => exit(1))
    return
  }
  // Match the DSH sessionStats boundaries. Parallel tool durations add up;
  // they are not mutually exclusive portions of elapsed wall time.
  let retries = 0, compactions = 0, modelMs = 0, toolMs = 0, start = null
  let firstStep = null, ttftMs = null
  ctx.on('agent/assistant-stream', ({ frame }) => {
    const delta = frame.chunk
    if (!delta || firstStep === null || ttftMs !== null) return
    if ((['text-delta', 'reasoning-delta'].includes(delta.type) && delta.text) ||
        (delta.type === 'tool-call-delta' && delta.argumentsDelta)) {
      ttftMs = performance.now() - firstStep
    }
  })
  const calls = new Map()
  ctx.on('session/event', (session, event) => {
    if (event.type === 'llm/retry-started') retries++
    if (event.type === 'compaction/start') compactions++
    if (event.type === 'step/start') {
      firstStep ??= performance.now()
      start = event.time
    }
    if (event.type === 'tool/call') calls.set(event.data.callId, event.time)
    if (event.type === 'tool/result') {
      const id = event.data.message.source.callId
      if (calls.has(id)) toolMs += Math.max(0, event.time - calls.get(id))
      calls.delete(id)
    }
    if (event.type === 'turn/end') emit({ type: 'counts', retries, compactions, ttftMs,
      modelMs: start === null ? modelMs : null, toolMs: calls.size ? null : toolMs })
    if (session.header.origin || session.header.agentPreset) emit({ type: 'unexpected_session' })
    if (event.type === 'request/header') {
      const { provider, model, reasoningEffort } = event.data.header.config
      emit({ type: 'route', provider, model, reasoningEffort })
    }
    if (event.type === 'assistant/message') {
      if (start !== null) modelMs += Math.max(0, event.time - start)
      start = null
      const { provider, model } = event.data.message.source
      emit({ type: 'source', provider, model })
    }
  })
}
