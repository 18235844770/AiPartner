from enum import StrEnum


class ModelProvider(StrEnum):
    DEEPSEEK = "deepseek"
    LOCAL = "local"
    CHATANYWHERE = "chatanywhere"


class ModelConfigKey(StrEnum):
    CONVERSATION = "conversation_model"
    DECISION = "decision_model"
    MEMORY = "memory_model"
    EMBEDDING = "embedding_model"
    ASR = "asr_model"
    TTS = "tts_model"


class ModelTaskType(StrEnum):
    """模型配置槽位。调用日志的业务细分在 ModelUsageTask，不写进这个枚举。"""

    CONVERSATION = "conversation"
    DECISION = "decision"
    MEMORY = "memory"
    EMBEDDING = "embedding"
    ASR = "asr"
    TTS = "tts"


class ModelUsageTask(StrEnum):
    """一次模型调用的业务用途。与模型配置槽位分开，避免破坏配置约束。"""

    CONVERSATION_DECISION = "conversation_decision"
    CONVERSATION_RESPONSE = "conversation_response"
    MEMORY_EXTRACTION = "memory_extraction"
    MEMORY_EVALUATION = "memory_evaluation"
    MEMORY_RELATION = "memory_relation"
    MEMORY_SUMMARY = "memory_summary"
    MEMORY_MAINTENANCE = "memory_maintenance"
    PROACTIVE_DECISION = "proactive_decision"
    PROACTIVE_RESPONSE = "proactive_response"


class ModelCallStatus(StrEnum):
    SUCCESS = "success"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


class BackgroundTaskType(StrEnum):
    MEMORY_EXTRACT = "memory_extract"
    MEMORY_EVALUATE = "memory_evaluate"
    MEMORY_EMBEDDING = "memory_embedding"
    MEMORY_RELATION = "memory_relation"
    MEMORY_SUMMARIZE = "memory_summarize"
    MEMORY_MAINTENANCE = "memory_maintenance"
    STATE_MAINTENANCE = "state_maintenance"
    PROACTIVE_CHECK = "proactive_check"


class BackgroundTaskStatus(StrEnum):
    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    RETRYING = "retrying"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


CONFIG_TASK_TYPES = {
    ModelConfigKey.CONVERSATION: ModelTaskType.CONVERSATION,
    ModelConfigKey.DECISION: ModelTaskType.DECISION,
    ModelConfigKey.MEMORY: ModelTaskType.MEMORY,
    ModelConfigKey.EMBEDDING: ModelTaskType.EMBEDDING,
    ModelConfigKey.ASR: ModelTaskType.ASR,
    ModelConfigKey.TTS: ModelTaskType.TTS,
}

LOCAL_MODEL_CONFIG_KEYS = frozenset(
    {
        ModelConfigKey.EMBEDDING,
        ModelConfigKey.ASR,
        ModelConfigKey.TTS,
    }
)
