#!/usr/bin/env python3
import argparse
import hashlib
import os
import shutil
import struct
import sys
from pathlib import Path
import yaml

TARGET_TYPE_TO_BYTE = {
    "executable": 1,
    "static": 2,
    "dynamic": 3,
    "shared": 3,
}

BYTE_TO_TARGET_TYPE = {
    1: "executable",
    2: "static",
    3: "dynamic",
}

VALID_CSTD_BYTES = {90, 99, 11, 17, 23}
CSTD_ALIASES = {
    "89": 90,
    "c89": 90,
    "90": 90,
    "c90": 90,
    "99": 99,
    "c99": 99,
    "11": 11,
    "c11": 11,
    "17": 17,
    "c17": 17,
    "23": 23,
    "c23": 23,
}

PROJECT_ROOT = Path(__file__).resolve().parent.parent
NINJA_DIR = Path("build/ninja")

def to_ninja_root_rel(path_str: str) -> str:
    p = Path(path_str)
    if not p.is_absolute():
        rel_from_root = p
    else:
        try:
            rel_from_root = p.resolve().relative_to(PROJECT_ROOT)
        except ValueError:
            return p.as_posix()

    return (Path("../..") / rel_from_root).as_posix()

def parse_cstd(value) -> int:
    if value is None or isinstance(value, bool):
        return 17
    if isinstance(value, int):
        key = str(value)
    else:
        key = str(value).strip().lower()
        
    if key not in CSTD_ALIASES:
        raise ValueError(f"Unsupported cstd value: {key}.")
    
    return CSTD_ALIASES[key]

def flatten_flags(items) -> list[str]:
    if items is None:
        return []
    
    if not isinstance(items, list):
        return [str(items)]

    result: list[str] = []
    for item in items:
        if isinstance(item, list):
            result.extend(flatten_flags(item))
        elif item is not None:
            result.append(str(item))
            
    return result

def collect_sources(src_dir: Path) -> list[str]:
    if not src_dir.exists():
        return []
    
    return sorted(
        p.as_posix()
        for p in src_dir.rglob("*.c")
        if p.is_file()
    )

def collect_named_dirs_from_libs(root: Path, dir_name: str) -> list[str]:
    dirs: list[str] = []
    lib_root = root / "lib"
    
    if lib_root.exists():
        for pkg_dir in sorted(lib_root.iterdir()):
            if not pkg_dir.is_dir():
                continue
            
            pkg_lib = pkg_dir / dir_name
            if pkg_lib.is_dir():
                dirs.append(pkg_lib.as_posix())
                
    return dirs

def collect_include_dirs(root: Path) -> list[str]:
    dirs = collect_named_dirs_from_libs(root, 'include')
    inc_root = root / "include"
    
    if inc_root.exists():
        dirs.append(inc_root.as_posix())
        dirs.extend(sorted(p.as_posix() for p in inc_root.rglob("*") if p.is_dir()))

    return dirs

def collect_lib_dirs(root: Path) -> list[str]:
    return collect_named_dirs_from_libs(root, 'lib')

def collect_library_names(root: Path) -> list[str]:
    libs: list[str] = []
    lib_root = root / "lib"
    
    if lib_root.exists():
        for pkg_dir in sorted(lib_root.iterdir()):
            if not pkg_dir.is_dir():
                continue
            
            pkg_lib = pkg_dir / "lib"
            if pkg_lib.is_dir():
                for entry in sorted(pkg_lib.iterdir()):
                    if entry.is_file():
                        libs.append(entry.name)
                        
    return libs

def output_artifact_path(config: str, target_name: str, target_type: str) -> str:
    is_win = os.name == "nt"
    base = Path("out") / config
    
    if target_type == "executable":
        name = f"{target_name}.exe" if is_win else target_name
    elif target_type == "static":
        name = f"lib{target_name}.a"
    elif target_type in ("dynamic", "shared"):
        if is_win:
            name = f"{target_name}.dll"
        elif sys.platform == "darwin":
            name = f"lib{target_name}.dylib"
        else:
            name = f"lib{target_name}.so"
    else:
        raise ValueError(f"Unsupported target_type: '{target_type}'.")
    
    return (base / name).as_posix()

def obj_path(config: str, src_file: str) -> str:
    rel = Path(src_file)
    flat_name = "__".join(rel.with_suffix(".o").parts)
    return (Path("build/obj") / config / flat_name).as_posix()

def ninja_escape_path(p: str) -> str:
    return p.replace(" ", "$ ").replace(":", "$:")

def cstr(value: str) -> bytes:
    return value.encode("utf-8") + b"\x00"

def read_cstr(buf: bytes, pos: int, end: int) -> tuple[str, int]:
    nul = buf.find(b"\x00", pos, end)
    if nul == -1:
        raise ValueError("Unterminated string in buildcache.dat")
    
    return buf[pos:nul].decode("utf-8"), nul + 1

def read_cstrs_range(buf: bytes, start: int, end: int) -> list[str]:
    items: list[str] = []
    pos = start
    
    while pos < end:
        s, pos = read_cstr(buf, pos, end)
        if s != "" or pos <= end:
            items.append(s)
            
    return items

def write_cache_dat(
    cache_path: Path,
    target_name: str,
    target_type: str,
    cstd: int,
    sources: list[str],
    include_dirs: list[str],
    libraries: list[str],
    config_entries: list[dict],
) -> None:
    m = len(config_entries)
    if m == 0 or m > 255:
        raise ValueError("Number of configs must be between 1 and 255.")
    if target_type not in TARGET_TYPE_TO_BYTE:
        raise ValueError(f"Unsupported target_type '{target_type}'.")
    if cstd not in VALID_CSTD_BYTES:
        raise ValueError(f"Unsupported cstd byte '{cstd}'.")

    sec1 = b"".join(cstr(s) for s in sources)
    sec2 = b"".join(cstr(d) for d in include_dirs)
    sec4 = b"".join(cstr(lib) for lib in libraries)

    header_size = 12
    a_pos = header_size + len(sec1)

    sec3_header = bytearray()
    sec3_header += cstr(target_name)
    sec3_header.append(cstd)
    sec3_header.append(TARGET_TYPE_TO_BYTE[target_type])
    sec3_header.append(m)

    b1_table_offset = len(sec3_header)
    if m > 1:
        sec3_header += b"\x00\x00\x00\x00" * (m - 1)

    encoded_configs: list[bytearray] = []
    for cfg in config_entries:
        cflags = cfg["cflags"]
        ldflags = cfg["ldflags"]
        
        if len(cflags) > 255:
            raise ValueError(f"Config '{cfg['name']}' has more than 255 cflags.")

        blob = bytearray()
        blob += cstr(cfg["name"])
        blob += cstr(cfg["cc"])
        blob.append(1 if cfg.get("dirty") else 0)
        blob.append(len(cflags))
        
        for f in cflags:
            blob += cstr(f)
        for f in ldflags:
            blob += cstr(f)
            
        encoded_configs.append(blob)

    b_pos = a_pos + len(sec2)
    cursor = b_pos + len(sec3_header)
    
    for idx in range(1, m):
        cursor += len(encoded_configs[idx - 1])
        struct.pack_into("<I", sec3_header, b1_table_offset + (idx - 1) * 4, cursor)

    sec3 = bytes(sec3_header) + b"".join(encoded_configs)
    c_pos = b_pos + len(sec3)

    full_bytes = struct.pack("<III", a_pos, b_pos, c_pos) + sec1 + sec2 + sec3 + sec4
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_bytes(full_bytes)

def read_cache_dat(cache_path: Path) -> dict | None:
    if not cache_path.exists():
        return None
    try:
        buf = cache_path.read_bytes()
        if len(buf) < 12:
            return None
        
        a_pos, b_pos, c_pos = struct.unpack_from("<III", buf, 0)
        if not (12 <= a_pos <= b_pos <= c_pos <= len(buf)):
            return None

        sources = read_cstrs_range(buf, 12, a_pos)
        include_dirs = read_cstrs_range(buf, a_pos, b_pos)
        libraries = read_cstrs_range(buf, c_pos, len(buf))

        pos = b_pos
        target_name, pos = read_cstr(buf, pos, c_pos)
        
        if pos + 3 > c_pos:
            return None
        
        cstd_byte = buf[pos]
        t_byte = buf[pos + 1]
        m = buf[pos + 2]
        pos += 3
        
        if cstd_byte not in VALID_CSTD_BYTES:
            return None
        if t_byte not in BYTE_TO_TARGET_TYPE or m == 0:
            return None

        extra_offsets_bytes = (m - 1) * 4
        if pos + extra_offsets_bytes > c_pos:
            return None

        first_cfg_abs = pos + extra_offsets_bytes
        cfg_starts = [pos + extra_offsets_bytes]
        
        for idx in range(m - 1):
            off = struct.unpack_from("<I", buf, pos + idx * 4)[0]
            cfg_starts.append(off)
            
        cfg_ends = cfg_starts[1:] + [c_pos]
        configs: dict[str, dict] = {}
        
        for i in range(m):
            c_start = cfg_starts[i]
            c_end = cfg_ends[i]
            
            if not (first_cfg_abs <= c_start <= c_end <= c_pos):
                return None

            p = c_start
            cfg_name, p = read_cstr(buf, p, c_end)
            cc_name, p = read_cstr(buf, p, c_end)
            
            if p + 2 > c_end:
                return None
            
            dirty = bool(buf[p])
            n_cflags = buf[p + 1]
            p += 2
            cflags: list[str] = []
            
            for _ in range(n_cflags):
                fl, p = read_cstr(buf, p, c_end)
                cflags.append(fl)

            ldflags = read_cstrs_range(buf, p, c_end)
            configs[cfg_name] = {
                "name": cfg_name,
                "cc": cc_name,
                "dirty": dirty,
                "cflags": cflags,
                "ldflags": ldflags,
            }

        return {
            "target_name": target_name,
            "target_type": BYTE_TO_TARGET_TYPE[t_byte],
            "cstd": cstd_byte,
            "sources": sources,
            "include_dirs": include_dirs,
            "libraries": libraries,
            "configs": configs,
        }
    except (OSError, struct.error, UnicodeDecodeError, ValueError) as e:
        print(f"Warning: failed to read {cache_path} ({e}); ignoring cache.", file=sys.stderr)
        return None

def remove_config_artifacts(config_name: str) -> None:
    paths_to_remove = [
        Path(f"build/ninja/{config_name}.ninja"),
        Path(f"build/obj/{config_name}"),
        Path(f"out/{config_name}"),
    ]
    
    for p in paths_to_remove:
        if p.is_symlink() or p.is_file():
            p.unlink(missing_ok=True)
        elif p.is_dir():
            shutil.rmtree(p, ignore_errors=True)

def cleanup_removed_source_objs(config_name: str, prev_sources: list[str], curr_sources: list[str]) -> None:
    for src in set(prev_sources) - set(curr_sources):
        obj = Path(obj_path(config_name, src))
        dep = Path(f"{obj.as_posix()}.d")
        obj.unlink(missing_ok=True)
        dep.unlink(missing_ok=True)

def quote_arg(arg: str) -> str:
    return f'"{arg}"' if " " in arg else arg

def generate_ninja(
    ninja_file: Path,
    output_path: str,
    target_type: str,
    cstd: int,
    cc: str,
    config: str,
    cflags: list[str],
    ldflags: list[str],
    include_dirs: list[str],
    lib_dirs: list[str],
    sources: list[str],
) -> None:
    std_flag = [f"-std=c{cstd}"] if cstd in VALID_CSTD_BYTES else []
    inc_flags = [quote_arg(f"-I{to_ninja_root_rel(d)}") for d in include_dirs]
    lib_flags = [quote_arg(f"-L{to_ninja_root_rel(d)}") for d in lib_dirs]
    all_cflags = " ".join([*std_flag, *cflags, *inc_flags, "-MMD", "-MF"])
    all_ldflags = " ".join([*lib_flags, *ldflags])
    
    lines: list[str] = [
        f"cc = {quote_arg(cc)}",
        f"cflags = {all_cflags}",
        "",
        "rule cc",
        '  command = $cc $cflags "$out.d" -c "$in" -o "$out"',
        "  description = CC $in",
        "  depfile = $out.d",
        "  deps = gcc",
        "",
    ]

    if target_type == "static":
        lines.extend([
            "rule ar",
            '  command = ar rcs "$out" $in',
            "  description = AR $out",
            "",
        ])
    elif target_type in ("dynamic", "shared"):
        lines.extend([
            f"ldflags = {all_ldflags}",
            "rule link_shared",
            '  command = $cc -shared $in -o "$out" $ldflags',
            "  description = LINK_SHARED $out",
            "",
        ])
    else:
        lines.extend([
            f"ldflags = {all_ldflags}",
            "rule link_exe",
            '  command = $cc $in -o "$out" $ldflags',
            "  description = LINK $out",
            "",
        ])

    obj_entries: list[tuple[str, str]] = []
    for src in sources:
        obj = to_ninja_root_rel(obj_path(config, src))
        src_rel = to_ninja_root_rel(src)
        obj_entries.append((obj, src_rel))
        lines.append(f"build {ninja_escape_path(obj)}: cc {ninja_escape_path(src_rel)}")

    lines.append("")
    objs_joined = " ".join(ninja_escape_path(obj) for obj, _ in obj_entries)
    out_escaped = ninja_escape_path(to_ninja_root_rel(output_path))

    rule_map = {
        "static": "ar",
        "dynamic": "link_shared",
        "shared": "link_shared",
        "executable": "link_exe",
    }
    
    lines.append(f"build {out_escaped}: {rule_map[target_type]} {objs_joined}")
    lines.append("")
    lines.append(f"default {out_escaped}")
    lines.append("")

    ninja_file.parent.mkdir(parents=True, exist_ok=True)
    ninja_file.write_text("\n".join(lines), encoding="utf-8")

def main() -> int:
    parser = argparse.ArgumentParser(description="Generate Ninja build files from buildconfig.yaml.")
    parser.add_argument("config", nargs="?", help="Optional config name; omit to process all configs")
    args = parser.parse_args()

    root = Path(__file__).resolve().parent.parent
    os.chdir(root)

    config_path = Path("build/buildconfig.yaml")
    if not config_path.exists():
        print(f"Missing {config_path}", file=sys.stderr)
        return 1

    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    configs_raw = data.get("configs") or {}
    if not configs_raw:
        print("No configs defined under 'configs:' in build/buildconfig.yaml", file=sys.stderr)
        return 1

    sources = collect_sources(Path("src"))
    if not sources:
        print("No .c source files found in src/", file=sys.stderr)
        return 1

    include_dirs = collect_include_dirs(PROJECT_ROOT)
    lib_dirs = collect_lib_dirs(PROJECT_ROOT)
    libraries = collect_library_names(PROJECT_ROOT)

    target_name = data.get("target_name") or root.name
    target_type = data.get("target_type") or "executable"
    
    if target_type not in TARGET_TYPE_TO_BYTE:
        print(f"Unrecognized target type: {target_type}", file=sys.stderr)
        return 1
    
    try:    
        cstd = parse_cstd(data.get("cstd"))
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    
    global_cc = data.get("cc") or "gcc"

    parsed_configs = {
        name: {
            "name": name,
            "cc": (val or {}).get("cc") or global_cc,
            "dirty": False,
            "cflags": flatten_flags((val or {}).get("cflags")),
            "ldflags": flatten_flags((val or {}).get("ldflags")),
        }
        for name, val in configs_raw.items()
    }

    if args.config and args.config not in parsed_configs:
        print(f"Unknown config '{args.config}'. Available: {', '.join(parsed_configs.keys())}", file=sys.stderr)
        return 1

    prev_cache = read_cache_dat(Path("build/buildcache.dat"))
    full_run = args.config is None
    target_cfgs = list(parsed_configs.keys()) if full_run else [args.config]

    globals_changed = (
        prev_cache is None
        or prev_cache["sources"] != sources
        or prev_cache["include_dirs"] != include_dirs
        or prev_cache["libraries"] != libraries
        or prev_cache["target_name"] != target_name
        or prev_cache["target_type"] != target_type
        or prev_cache["cstd"] != cstd
    )

    next_configs = {name: dict(cfg) for name, cfg in prev_cache["configs"].items()} if prev_cache else {}

    if full_run:
        ninja_dir = Path("build/ninja")
        ninja_names = {p.stem for p in ninja_dir.glob("*.ninja")} if ninja_dir.exists() else set()
        for stale_name in sorted((set(next_configs.keys()) | ninja_names) - set(parsed_configs.keys())):
            remove_config_artifacts(stale_name)
            next_configs.pop(stale_name, None)

    for name, cfg in parsed_configs.items():
        if name in next_configs:
            if name in target_cfgs:
                next_configs[name].update(cfg)
            elif globals_changed:
                next_configs[name]["dirty"] = True
        else:
            next_configs[name] = dict(cfg)

    for cfg_name in target_cfgs:
        entry = next_configs[cfg_name]
        prev_cfg = prev_cache["configs"].get(cfg_name) if prev_cache else None
        prev_sources = prev_cache["sources"] if prev_cache else []

        cleanup_removed_source_objs(cfg_name, prev_sources, sources)

        ninja_file = Path(f"build/ninja/{cfg_name}.ninja")
        output_path = output_artifact_path(cfg_name, target_name, target_type)
        
        needs_regen = (not ninja_file.exists()) or globals_changed
        if not needs_regen:
            needs_regen = (
                prev_cfg is None
                or prev_cfg["dirty"]
                or prev_cfg["cc"] != entry["cc"]
                or prev_cfg["cflags"] != entry["cflags"]
                or prev_cfg["ldflags"] != entry["ldflags"]
            )
            
        if needs_regen:
            generate_ninja(
                ninja_file=ninja_file,
                output_path=output_path,
                target_type=target_type,
                cstd=cstd,
                cc=entry["cc"],
                config=cfg_name,
                cflags=entry["cflags"],
                ldflags=entry["ldflags"],
                include_dirs=include_dirs,
                lib_dirs=lib_dirs,
                sources=sources,
            )

        entry["dirty"] = False

    write_cache_dat(
        cache_path=Path("build/buildcache.dat"),
        target_name=target_name,
        target_type=target_type,
        cstd=cstd,
        sources=sources,
        include_dirs=include_dirs,
        libraries=libraries,
        config_entries=list(next_configs.values()),
    )

    return 0

if __name__ == "__main__":
    raise SystemExit(main())