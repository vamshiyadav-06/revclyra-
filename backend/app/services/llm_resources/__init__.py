"""Multi-user LLM resource management (shared capacity, fair allocation, quotas, wait queue, usage history).

Components (see each module):
- policy.ProviderRegistry      effective limits: LLM_* settings + administrator overrides, per-user limits
- manager.LLMResourceManager   user admission, per-call leases (provider/key quota groups), usage recording
- queue.RequestQueueManager    fair wait queue when every provider is only temporarily out of capacity
- accounting.UsageAccountingService  persistent history in PostgreSQL (llm_usage_events, llm_resource_events)
- atomic                       the Lua scripts (Redis) and their in-process equivalents

Existing components keep their roles: LLMService walks providers/keys/models (FallbackManager role) with
llm_routing ordering them (DynamicModelSelector, "scored" strategy), ModelCooldowns + llm_circuit handle failures,
provider_keys holds the API key pool and llm_health is the ProviderHealthMonitor.
"""
