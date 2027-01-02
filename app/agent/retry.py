import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError


def call_with_retry[T](
    fn: Callable[[], T],
    *,
    max_retries: int = 2,
    timeout_seconds: float = 10.0,
    retry_delay_seconds: float = 0.1,
) -> tuple[T, int]:
    """Run fn() with a wall-clock timeout and bounded retries.

    Returns (result, retries_used). Raises the last exception if all attempts fail.
    """
    last_exc: Exception | None = None
    attempts = max_retries + 1

    for attempt in range(attempts):
        executor = ThreadPoolExecutor(max_workers=1)
        try:
            future = executor.submit(fn)
            try:
                result = future.result(timeout=timeout_seconds)
            except FutureTimeoutError as exc:
                future.cancel()
                raise TimeoutError(f"Operation timed out after {timeout_seconds}s.") from exc
            return result, attempt
        except Exception as exc:
            last_exc = exc
            if attempt < max_retries and retry_delay_seconds > 0:
                time.sleep(retry_delay_seconds)
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    assert last_exc is not None
    raise last_exc
