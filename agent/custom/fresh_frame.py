"""只重试取图。失败时不把空图或上一帧交给业务做判断。"""
from contextlib import contextmanager
from contextvars import ContextVar
import time

import numpy as np

import mfaalog
from platform_waits import platform_timeout


_RETRY_INTERVAL = 0.1
_CAPTURE_TIMEOUT = platform_timeout(3.0, 6.0)
_deadline = ContextVar("capture_deadline", default=None)


@contextmanager
def capture_deadline(deadline):
    """将等待循环的截止时间传给嵌套识别函数，不影响其他任务或下一次操作。"""
    outer = _deadline.get()
    token = _deadline.set(min(outer, deadline) if outer is not None else deadline)
    try:
        yield
    finally:
        _deadline.reset(token)


class CaptureError(RuntimeError):
    """截图不可用，调用方须退出，不能按未命中处理或尝试恢复操作。"""


class CaptureStopped(CaptureError):
    """用户主动停止，无需报告设备故障。"""


def _guard(tasker):
    if tasker.stopping:
        raise CaptureStopped("任务已停止，已取消截图。")


def _capture_once(tasker, controller, run_capture, normalize):
    if run_capture:
        # 编队等场景的 Agent 作业状态查询可能挂起。仅允许使用专用的
        # 无输入、无恢复分支的 ColorMatch 节点，成功才可读取本轮缓存。
        detail = run_capture()
        if not detail or not detail.status.succeeded:
            return None
        _guard(tasker)
        image = controller.cached_image
    else:
        job = controller.post_screencap().wait()
        # Maa 的 get() 实际读取控制器缓存，wait() 返回并不代表作业成功。
        if not getattr(job, "succeeded", False):
            return None
        _guard(tasker)
        image = job.get()
    if image is None or (isinstance(image, np.ndarray) and not image.size):
        return None
    if normalize:
        image = normalize(image)
    if isinstance(image, np.ndarray) and (not image.size or image.ndim not in (2, 3)):
        return None
    return image


def capture_timed_frame(context, controller, *, deadline=None, run_capture=None, normalize=None,
                        stop_on_failure=True, on_retry=None):
    """返回有效帧和该帧的请求时间。外层截止时间只会缩短补采预算。"""
    tasker = context.tasker
    started = time.monotonic()
    limit = started + _CAPTURE_TIMEOUT
    for end in (deadline, _deadline.get()):
        if end is not None:
            limit = min(limit, end)
    error = None
    requested = started
    retrying = False
    while True:
        _guard(tasker)
        try:
            image = _capture_once(tasker, controller, run_capture, normalize)
        except CaptureStopped:
            raise
        except (RuntimeError, OSError, ValueError, AttributeError, TypeError) as exc:
            error = exc
            image = None
        _guard(tasker)
        if image is not None and (not retrying or time.monotonic() < limit):
            return image, requested
        if time.monotonic() + _RETRY_INTERVAL >= limit:
            break
        if not retrying and on_retry:
            on_retry()
        retrying = True
        time.sleep(_RETRY_INTERVAL)
        requested = time.monotonic()
        if requested >= limit:
            break

    _guard(tasker)
    message = "截图失败，未能在时限内获取新的游戏画面，已停止操作。请检查设备连接和游戏画面，确认上一步操作结果后重试。"
    if error:
        mfaalog.diagnostic(f"[截图] {error}")
    if stop_on_failure:
        mfaalog.error(message)
        # 仅返回动作失败可能触发外层 Pipeline 的恢复、换人或重试。异步
        # 停止当前实例，不能在自己的回调里等待停止作业完成。
        stop = getattr(tasker, "post_stop", None)
        if stop:
            try:
                stop()
            except (RuntimeError, OSError) as exc:
                mfaalog.warning(f"未能发送停止请求，请手动停止任务并检查设备连接。{exc}")
    raise CaptureError(message) from error


def capture_frame(context, controller, **kwargs):
    return capture_timed_frame(context, controller, **kwargs)[0]
