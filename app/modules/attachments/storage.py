"""Локальне сховище вкладень (каталог поза web-root, у Docker-томі). Інтерфейс простий, щоб за потреби замінити на S3."""
import hashlib
import logging
import os
from pathlib import Path

log = logging.getLogger("oms.attachments")


class TooLarge(Exception):
    pass


class LocalStorage:
    def __init__(self, root: str):
        self.root = Path(root).resolve()

    def path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root not in p.parents:  # ключі генерує сервер, але шлях за межі каталогу неможливий і за помилки
            raise ValueError("key outside storage root")
        return p

    def save(self, key: str, fileobj, max_bytes: int) -> tuple[int, str]:
        """Пише файл потоково в тимчасовий, перевіряє розмір і лише потім перейменовує. Повертає (розмір, sha256)."""
        dest = self.path(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        digest, size = hashlib.sha256(), 0
        try:
            with open(tmp, "wb") as out:
                while True:
                    chunk = fileobj.read(1 << 16)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        raise TooLarge()
                    digest.update(chunk)
                    out.write(chunk)
            os.chmod(tmp, 0o640)
            os.replace(tmp, dest)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return size, digest.hexdigest()

    def delete(self, key: str) -> None:
        try:
            self.path(key).unlink(missing_ok=True)
        except ValueError:
            log.warning("відхилено видалення за межами сховища: %s", key)
        except OSError:
            log.exception("не вдалося видалити файл вкладення %s", key)
