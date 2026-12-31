"""macOS에서 주 스레드의 실행 루프(run loop)를 돌린다.

사진 앱 연동(PhotoKit)은 결과를 주 스레드의 실행 루프로 전달하는 경우가 있다.
주 스레드가 HTTP 서버만 돌리고 있으면 그 결과가 도착하지 못하므로, macOS에서는
서버를 다른 스레드로 보내고 주 스레드는 이 모듈로 실행 루프를 돈다.
"""
from __future__ import annotations

import sys
import threading
import time

_running = threading.Event()


def available() -> bool:
    if sys.platform != "darwin":
        return False
    try:
        import Foundation  # noqa: F401
    except Exception:
        return False
    return True


def is_running() -> bool:
    """주 스레드가 실행 루프를 돌고 있는가."""
    return _running.is_set()


def pump(seconds: float) -> None:
    """지금 스레드(주 스레드)의 실행 루프를 최대 seconds 초 동안 돌린다."""
    import Foundation

    started = time.monotonic()
    Foundation.NSRunLoop.currentRunLoop().runMode_beforeDate_(
        Foundation.NSDefaultRunLoopMode, Foundation.NSDate.dateWithTimeIntervalSinceNow_(seconds)
    )
    if time.monotonic() - started < 0.002:
        time.sleep(0.01)  # 처리할 것이 없으면 곧바로 돌아오므로, CPU를 태우지 않게 잠깐 쉰다


def run() -> None:
    """주 스레드에서 호출한다. Ctrl+C(KeyboardInterrupt)가 올 때까지 실행 루프를 돈다."""
    import Foundation

    try:  # 입력 원천이 하나도 없으면 실행 루프가 기다리지 않으므로 빈 포트를 하나 달아 둔다
        Foundation.NSRunLoop.currentRunLoop().addPort_forMode_(Foundation.NSMachPort.port(), Foundation.NSDefaultRunLoopMode)
    except Exception:
        pass
    _running.set()
    try:
        while True:
            pump(0.2)
    finally:
        _running.clear()


def run_while(alive, start=None) -> None:
    """주 스레드에서 호출한다. start() 를 부른 뒤 alive() 가 참인 동안 실행 루프를 돈다."""
    _running.set()
    try:
        if start is not None:
            start()  # 실행 루프가 돌고 있다고 표시한 뒤에 일을 시작해야 순서가 꼬이지 않는다
        while alive():
            pump(0.05)
    finally:
        _running.clear()


def wait(done: threading.Event, timeout: float) -> bool:
    """실행 루프로 전달되는 결과를 기다린다. 기다릴 방법이 없으면 곧바로 False."""
    if threading.current_thread() is threading.main_thread():
        deadline = time.monotonic() + timeout
        while not done.is_set() and time.monotonic() < deadline:
            pump(0.05)
        return done.is_set()
    if is_running():
        return done.wait(timeout)
    return False


def can_wait() -> bool:
    return threading.current_thread() is threading.main_thread() or is_running()
