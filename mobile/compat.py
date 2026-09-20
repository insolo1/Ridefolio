"""Совместимость с упаковкой serious_python на Android.

На телефоне site-packages лежит внутри ``sitepackages.zip``: импорт работает
через zipimport, но ``open()`` по пути вида
``.../sitepackages.zip/branca/_cnames.json`` падает с NotADirectoryError.

branca/folium читают свои JSON-данные обычным ``open()`` — подменяем его
обёрткой: если путь указывает «внутрь» sitepackages.zip, читаем файл прямо из
архива. Для всех остальных путей поведение не меняется.

Matplotlib (3.11) требует реальную директорию ``mpl-data`` (matplotlibrc,
шрифты, stylelib), а ``get_data_path()`` зашит на ``Path(__file__)``:
- до импорта matplotlib извлекаем ``matplotlib/mpl-data/`` из zip в кэш и
  выставляем ``MATPLOTLIBRC`` (+ ``MPLCONFIGDIR``) — иначе его импорт падает
  с «Could not find matplotlibrc file»;
- после импорта (``fix_matplotlib()``) подменяем ``get_data_path()`` на
  извлечённую директорию.

Важно: ``font_manager.fontManager`` создаётся при первом импорте matplotlib,
когда ``get_data_path()`` ещё указывает внутрь zip — то есть с ПУСТЫМ списком
шрифтов. Модули ``matplotlib.text`` / ``backends.backend_agg`` привязывают
этот singleton по имени (``from ... import fontManager``), поэтому подмена
атрибута ``font_manager.fontManager`` на новый объект их не лечит: они
продолжают держать старый пустой менеджер и падают с
«Failed to find font DejaVu Sans ... fallback ... disabled». Поэтому мы
добавляем шрифты в существующий singleton через ``addfont()`` (in-place).

Импортировать ДО первого ``import folium`` / ``import matplotlib`` (патч
опен'а и подготовка matplotlib применяются при импорте).
"""
from __future__ import annotations

import builtins
import io
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

_ZIP_MARKERS = ("sitepackages.zip", "site-packages.zip")
_MPL_DATA_PREFIX = "matplotlib/mpl-data/"
_FONT_SUFFIXES = (".ttf", ".otf")
_real_open = builtins.open
_MPL_EXTRACTED: str | None = None
_FONT_EXTRACTED: str | None = None
_FONTS_REGISTERED = False


def _safe_open(file, *args, **kwargs):
    if isinstance(file, (str, os.PathLike)):
        path = os.fspath(file)
        if any(m in path for m in _ZIP_MARKERS):
            for marker in _ZIP_MARKERS:
                idx = path.find(marker)
                if idx < 0:
                    continue
                zpath = path[: idx + len(marker)]
                inner = path[idx + len(marker) :].lstrip("/\\")
                if not zpath or not inner or not os.path.exists(zpath):
                    break
                try:
                    with zipfile.ZipFile(zpath) as zf:
                        raw = zf.read(inner)
                except (KeyError, OSError, RuntimeError, ValueError):
                    break
                if "b" in (args[0] if args else kwargs.get("mode", "r")):
                    return io.BytesIO(raw)
                return io.TextIOWrapper(
                    io.BytesIO(raw),
                    encoding=kwargs.get("encoding") or "utf-8",
                    errors=kwargs.get("errors"),
                    newline=kwargs.get("newline"),
                )
    return _real_open(file, *args, **kwargs)


def _find_sitepackages_zip() -> str | None:
    """The zip with site-packages as seen through sys.path (Android)."""
    for entry in list(sys.path):
        if isinstance(entry, str) and any(m in entry for m in _ZIP_MARKERS):
            if os.path.isfile(entry):
                return entry
    for entry in list(sys.path):
        if (
            isinstance(entry, str)
            and entry.lower().endswith(".zip")
            and os.path.isfile(entry)
        ):
            return entry
    return None


def _zip_from_module(module) -> str | None:
    """Recover the sitepackages zip path from ``module.__file__``.

    matplotlib may be imported from inside ``sitepackages.zip``; its
    ``__file__`` then embeds the archive path even when ``sys.path`` does
    not spell it the way we expect.
    """
    path = os.fspath(getattr(module, "__file__", "") or "")
    low = path.lower()
    for marker in _ZIP_MARKERS:
        idx = low.find(marker)
        if idx >= 0:
            candidate = path[: idx + len(marker)]
            if os.path.isfile(candidate):
                return candidate
    idx = low.find(".zip")
    if idx > 0:
        candidate = path[: idx + 4]
        if os.path.isfile(candidate):
            return candidate
    return None


def _extract_zip_prefix(zpath: str, prefix: str, target: Path) -> bool:
    try:
        with zipfile.ZipFile(zpath) as zf:
            for name in zf.namelist():
                if not name.startswith(prefix) or name.endswith("/"):
                    continue
                out = target / name[len(prefix):]
                out.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(name) as src, _real_open(out, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile):
        return False
    return True


def _extract_fonts(zpath: str) -> None:
    """Extract just the matplotlib font files (fallback for the full mpl-data)."""
    global _FONT_EXTRACTED
    target = Path(tempfile.gettempdir()) / "matplotlib" / "fonts"
    if target.is_dir() and any(target.rglob("*.ttf")):
        _FONT_EXTRACTED = str(target)
        return
    prefix = _MPL_DATA_PREFIX + "fonts/"
    try:
        with zipfile.ZipFile(zpath) as zf:
            found = False
            for name in zf.namelist():
                if not name.startswith(prefix) or name.endswith("/"):
                    continue
                if not name.lower().endswith(_FONT_SUFFIXES):
                    continue
                out = target / name[len(prefix):]
                out.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(name) as src, _real_open(out, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                found = True
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile):
        return
    if found:
        _FONT_EXTRACTED = str(target)


def _prepare_matplotlib() -> None:
    """Extract mpl-data from the zip and point matplotlib at it (pre-import)."""
    global _MPL_EXTRACTED
    zpath = _find_sitepackages_zip()
    if not zpath:
        return
    cache = Path(tempfile.gettempdir())
    mpl_dir = cache / "matplotlib"
    target = mpl_dir / "mpl-data"
    if not target.is_dir():
        _extract_zip_prefix(zpath, _MPL_DATA_PREFIX, target)
    if target.is_dir():
        _MPL_EXTRACTED = str(target)
    os.environ.setdefault("MPLCONFIGDIR", str(mpl_dir / "config"))
    rc = target / "matplotlibrc"
    if rc.is_file():
        os.environ.setdefault("MATPLOTLIBRC", str(rc))
    if not _MPL_EXTRACTED:
        _extract_fonts(zpath)


def _collect_font_files() -> list[str]:
    roots = []
    if _MPL_EXTRACTED:
        roots.append(Path(_MPL_EXTRACTED) / "fonts")
    elif _FONT_EXTRACTED:
        roots.append(Path(_FONT_EXTRACTED))
    files: list[str] = []
    seen: set[str] = set()
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if path.suffix.lower() in _FONT_SUFFIXES and str(path) not in seen:
                seen.add(str(path))
                files.append(str(path))
    return files


def _rebuild_font_manager() -> None:
    """Populate the existing matplotlib FontManager singleton in place.

    matplotlib instantiates ``fontManager`` at import time, when
    ``get_data_path()`` still points inside the sitepackages zip — so its font
    list is empty. Replacing ``font_manager.fontManager`` does not help, since
    ``matplotlib.text`` / ``backend_agg`` imported the old object by name.
    ``addfont()`` mutates the singleton everyone already holds.
    """
    global _FONT_EXTRACTED, _FONTS_REGISTERED

    try:
        from matplotlib import font_manager
    except Exception:
        return

    if not _MPL_EXTRACTED and not _FONT_EXTRACTED:
        zpath = _find_sitepackages_zip() or _zip_from_module(
            sys.modules.get("matplotlib"))

        if zpath:
            _extract_fonts(zpath)

    if _FONTS_REGISTERED:
        return

    fonts = _collect_font_files()
    if not fonts:
        return

    fm = font_manager.fontManager
    added = 0
    for path in fonts:
        try:
            fm.addfont(path)
            added += 1
        except Exception:
            continue

    try:
        fm.findfont("DejaVu Sans")
        _FONTS_REGISTERED = True
    except Exception:
        # Last resort: build a populated manager and swap the module global.
        try:
            fresh = font_manager.FontManager()
            for path in fonts:
                try:
                    fresh.addfont(path)
                except Exception:
                    pass
            font_manager.fontManager = fresh
            fresh.findfont("DejaVu Sans")
            _FONTS_REGISTERED = True
        except Exception:
            pass

    try:
        import matplotlib
        matplotlib.rcParams["font.family"] = "DejaVu Sans"
        matplotlib.rcParams["axes.unicode_minus"] = False
    except Exception:
        pass


def fix_matplotlib() -> None:
    """Post-import patch: make matplotlib read data/fonts from the extracted dir."""
    global _MPL_EXTRACTED
    try:
        import matplotlib
    except Exception:
        return
    if _MPL_EXTRACTED and matplotlib.get_data_path() != _MPL_EXTRACTED:
        matplotlib.get_data_path = lambda: _MPL_EXTRACTED  # type: ignore[method-assign]
    _rebuild_font_manager()


if builtins.open is not _safe_open:
    builtins.open = _safe_open  # type: ignore[assignment]
_prepare_matplotlib()
fix_matplotlib()