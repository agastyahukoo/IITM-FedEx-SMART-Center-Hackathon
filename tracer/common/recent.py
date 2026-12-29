import threading
from collections import OrderedDict
from collections.abc import Callable


class Recent[K, V]:
    def __init__(self, most: int, size: Callable[[V], int] = lambda _: 1) -> None:
        self.most = most
        self.size = size
        self.held: OrderedDict[K, V] = OrderedDict()
        self.total = 0
        self.lock = threading.Lock()

    def __len__(self) -> int:
        return len(self.held)

    def get(self, key: K) -> V | None:
        with self.lock:
            if key in self.held:
                self.held.move_to_end(key)
                return self.held[key]
            return None

    def put(self, key: K, value: V) -> None:
        with self.lock:
            self.remove(key)
            self.held[key] = value
            self.total += self.size(value)
            while self.total > self.most and len(self.held) > 1:
                self.remove(next(iter(self.held)))

    def drop(self, key: K) -> None:
        with self.lock:
            self.remove(key)

    def remove(self, key: K) -> None:
        if key in self.held:
            self.total -= self.size(self.held.pop(key))
