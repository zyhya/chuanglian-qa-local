"""Bounded, batch-local reads shared by defect evidence and portable HTML reports."""

import stat
from contextlib import ExitStack, contextmanager
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

IMAGES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def safe_name(name):
    path = PurePosixPath(name)
    return (
        len(path.parts) >= 2
        and path.parts[0] in ("evidence", "reference", "缺陷截图")
        and ".." not in path.parts
        and name == path.as_posix()
        and name.isprintable()
        and len(name) <= 1024
        and ":" not in name
        and "\\" not in name
    )


def image_mime(data):
    # Some historical screen captures contain JPEG bytes in a .png file.
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


@contextmanager
def batch_reader(folder, archive):
    """Resolve evidence inside a single batch. Open its ZIP at most once, on demand."""
    with ExitStack() as files:
        zipped = None

        def read(name, limit):
            nonlocal archive, zipped
            if not safe_name(name):
                return None
            if folder:
                path = folder / name
                try:
                    if (
                        path.resolve() == path
                        and path.is_file()
                        and path.stat().st_size <= limit
                    ):
                        with path.open("rb") as file:
                            return file.read(limit + 1)
                except (OSError, RuntimeError):
                    pass

            try:
                if archive:
                    path, archive = archive, None
                    if not path.is_symlink() and path.is_file():
                        zipped = files.enter_context(ZipFile(path))
                if zipped:
                    info = zipped.getinfo(name)
                    if info.file_size <= limit and not stat.S_ISLNK(
                        info.external_attr >> 16
                    ):
                        with zipped.open(info) as file:
                            return file.read(limit + 1)
            except (
                KeyError,
                BadZipFile,
                RuntimeError,
                EOFError,
                OSError,
                ValueError,
                ZlibError,
            ):
                pass
            return None

        yield read
