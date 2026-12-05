"""兼容入口：流水线状态位于 workflow.status，这里只做转发。"""

from workflow.status import WorkflowError, invalidate, next_step, status

__all__ = ["WorkflowError", "invalidate", "next_step", "status"]
