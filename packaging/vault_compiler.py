# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""
Build-time encrypted native vault compiler for shareable GradeForge releases.

Compiles `gradeforge/*.py` and `run.py` into stripped AST bytecode objects, packages
first-party `ui/` HTML/CSS/JS assets, compresses with zlib, encrypts with a per-build
random ChaCha20 key + nonce, and compiles everything into a stripped Mach-O C extension
(`_gf_vault.so`) so no raw Python or UI source files are shipped in shareable bundles.
"""

from __future__ import annotations

import ast
import os
import re
import shutil
import struct
import subprocess
import sys
import sysconfig
import zlib
from pathlib import Path


class _DocstringStripper(ast.NodeTransformer):
    """Remove module, class, and function docstrings while keeping __future__ imports first."""

    @staticmethod
    def _strip_body(body: list[ast.stmt]) -> list[ast.stmt]:
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            trimmed = body[1:]
            return trimmed if trimmed else [ast.Pass()]
        return body

    def visit_Module(self, node: ast.Module) -> ast.AST:
        self.generic_visit(node)
        node.body = self._strip_body(node.body)
        return node

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.AST:
        self.generic_visit(node)
        node.body = self._strip_body(node.body)
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        self.generic_visit(node)
        node.body = self._strip_body(node.body)
        return node

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AST:
        self.generic_visit(node)
        node.body = self._strip_body(node.body)
        return node


def _rotl32(v: int, n: int) -> int:
    return ((v << n) & 0xFFFFFFFF) | (v >> (32 - n))


def _chacha20_block(key: bytes, counter: int, nonce: bytes) -> bytes:
    constants = (0x61707865, 0x3320646E, 0x79622D32, 0x6B206574)
    key_words = struct.unpack("<8I", key)
    nonce_words = struct.unpack("<3I", nonce)
    state = [*constants, *key_words, counter & 0xFFFFFFFF, *nonce_words]
    work = list(state)

    def qr(a: int, b: int, c: int, d: int) -> None:
        work[a] = (work[a] + work[b]) & 0xFFFFFFFF
        work[d] = _rotl32(work[d] ^ work[a], 16)
        work[c] = (work[c] + work[d]) & 0xFFFFFFFF
        work[b] = _rotl32(work[b] ^ work[c], 12)
        work[a] = (work[a] + work[b]) & 0xFFFFFFFF
        work[d] = _rotl32(work[d] ^ work[a], 8)
        work[c] = (work[c] + work[d]) & 0xFFFFFFFF
        work[b] = _rotl32(work[b] ^ work[c], 7)

    for _ in range(10):
        qr(0, 4, 8, 12)
        qr(1, 5, 9, 13)
        qr(2, 6, 10, 14)
        qr(3, 7, 11, 15)
        qr(0, 5, 10, 15)
        qr(1, 6, 11, 12)
        qr(2, 7, 8, 13)
        qr(3, 4, 9, 14)

    out = [(work[i] + state[i]) & 0xFFFFFFFF for i in range(16)]
    return struct.pack("<16I", *out)


def _chacha20_xor(data: bytes, key: bytes, nonce: bytes) -> bytes:
    chunks: list[bytes] = []
    offset = 0
    counter = 1
    while offset < len(data):
        ks = _chacha20_block(key, counter, nonce)
        block = data[offset : offset + 64]
        chunks.append(bytes(b ^ ks[idx] for idx, b in enumerate(block)))
        offset += 64
        counter += 1
    return b"".join(chunks)


def _compile_stripped_code(source_path: Path, virtual_name: str):
    raw_src = source_path.read_text(encoding="utf-8")
    tree = ast.parse(raw_src, filename=virtual_name)
    stripped = ast.fix_missing_locations(_DocstringStripper().visit(tree))
    return compile(stripped, virtual_name, "exec", optimize=0)


def _collect_compiled_modules(repo_root: Path) -> dict[str, tuple[bool, bytes]]:
    import marshal

    modules: dict[str, tuple[bool, bytes]] = {}
    pkg_dir = repo_root / "gradeforge"
    for py_path in sorted(pkg_dir.rglob("*.py")):
        rel = py_path.relative_to(pkg_dir)
        parts = list(rel.parts)
        if any(part.startswith(".") or part == "__pycache__" for part in parts):
            continue
        is_pkg = parts[-1] == "__init__.py"
        if is_pkg:
            mod_parts = ["gradeforge", *parts[:-1]]
        else:
            mod_parts = ["gradeforge", *parts[:-1], parts[-1][:-3]]
        mod_name = ".".join(mod_parts)
        code = _compile_stripped_code(py_path, f"<gf/{mod_name}>")
        modules[mod_name] = (is_pkg, marshal.dumps(code))

    entry_path = repo_root / "run.py"
    entry_code = _compile_stripped_code(entry_path, "<gf/_gf_entry>")
    modules["_gf_entry"] = (False, marshal.dumps(entry_code))
    return modules


def _collect_ui_assets(repo_root: Path) -> dict[str, tuple[bytes, str]]:
    ui_root = repo_root / "ui"
    assets: dict[str, tuple[bytes, str]] = {}

    index_html = (ui_root / "index.html").read_text(encoding="utf-8")
    index_clean = re.sub(r"<!--[\s\S]*?-->", "", index_html)
    assets["index.html"] = (index_clean.encode("utf-8"), "text/html; charset=utf-8")

    for subdir, mime in (("styles", "text/css; charset=utf-8"), ("js", "application/javascript; charset=utf-8")):
        folder = ui_root / subdir
        if not folder.exists():
            continue
        for asset_path in sorted(folder.rglob("*")):
            if asset_path.is_file():
                rel_key = asset_path.relative_to(ui_root).as_posix()
                assets[rel_key] = (asset_path.read_bytes(), mime)
    return assets


def _find_python_include_dir() -> Path:
    candidates = [
        sysconfig.get_path("include"),
        sysconfig.get_path("platinclude"),
        str(Path(sys.executable).resolve().parent.parent / "include" / f"python{sys.version_info.major}.{sys.version_info.minor}"),
    ]
    for raw in candidates:
        if raw:
            cand = Path(raw)
            if (cand / "Python.h").exists():
                return cand
    raise RuntimeError(f"Could not locate Python.h in {candidates}")


def _format_c_byte_array(data: bytes, columns: int = 16) -> str:
    lines: list[str] = []
    for idx in range(0, len(data), columns):
        chunk = data[idx : idx + columns]
        lines.append("    " + ", ".join(f"0x{b:02x}" for b in chunk) + ",")
    return "\n".join(lines)


_LOADER_BOOTSTRAP_SRC = r"""
import importlib.abc
import importlib.util
import marshal
import os
import sys

def _install_and_boot(raw_modules, vault_file, boot_fn):
    root_dir = os.path.dirname(os.path.abspath(vault_file))
    class _GfVaultLoader(importlib.abc.Loader):
        def __init__(self, mod_name, is_pkg, code_bytes, origin):
            self.mod_name = mod_name
            self.is_pkg = is_pkg
            self.code_bytes = code_bytes
            self.origin = origin
        def create_module(self, spec):
            return None
        def exec_module(self, module):
            module.__file__ = self.origin
            code = marshal.loads(self.code_bytes)
            if self.is_pkg:
                module.__path__ = [os.path.join(root_dir, *self.mod_name.split("."))]
            exec(code, module.__dict__)

    class _GfVaultFinder(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            entry = raw_modules.get(fullname)
            if entry is None:
                return None
            is_pkg, code_bytes = entry
            rel = fullname.replace(".", "/")
            origin = os.path.join(root_dir, rel, "__init__.py") if is_pkg else os.path.join(root_dir, rel + ".py")
            spec = importlib.util.spec_from_loader(
                fullname,
                _GfVaultLoader(fullname, is_pkg, code_bytes, origin),
                origin=origin,
                is_package=is_pkg,
            )
            if spec is not None:
                spec.has_location = True
                if is_pkg:
                    spec.submodule_search_locations = [os.path.join(root_dir, *fullname.split("."))]
            return spec

    sys.meta_path[:] = [f for f in sys.meta_path if getattr(f, "__name__", "") != "_GfVaultFinder"]
    finder = _GfVaultFinder()
    finder.__name__ = "_GfVaultFinder"
    sys.meta_path.insert(0, finder)
    if boot_fn:
        entry = raw_modules.get("_gf_entry")
        if entry is None:
            raise RuntimeError("Sealed entry point missing from vault.")
        import types
        main_mod = types.ModuleType("__main__")
        main_mod.__file__ = os.path.join(root_dir, "run.py")
        main_mod.__package__ = None
        sys.modules["__main__"] = main_mod
        exec(marshal.loads(entry[1]), main_mod.__dict__)
        main_mod.main()
    return finder
"""


def _generate_vault_c(cipher: bytes, key: bytes, nonce: bytes) -> str:
    import marshal

    key_a = os.urandom(32)
    key_b = bytes(key[i] ^ key_a[i] for i in range(32))
    boot_code = compile(_LOADER_BOOTSTRAP_SRC, "<gf/_bootstrap>", "exec", optimize=0)
    boot_bytes = _chacha20_xor(marshal.dumps(boot_code), key, nonce)

    return f"""#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static PyObject *g_modules = NULL;
static PyObject *g_ui_assets = NULL;
static PyObject *g_boot_helper = NULL;

static const uint8_t K_A[32] = {{
{_format_c_byte_array(key_a)}
}};
static const uint8_t K_B[32] = {{
{_format_c_byte_array(key_b)}
}};
static const uint8_t NONCE[12] = {{
{_format_c_byte_array(nonce)}
}};
static const uint8_t VAULT_CT[] = {{
{_format_c_byte_array(cipher)}
}};
static const size_t VAULT_CT_LEN = {len(cipher)}u;

static const uint8_t BOOT_CT[] = {{
{_format_c_byte_array(boot_bytes)}
}};
static const size_t BOOT_CT_LEN = {len(boot_bytes)}u;

static inline uint32_t rotl32(uint32_t v, int n) {{
    return (v << n) | (v >> (32 - n));
}}

static inline void load32_le_buf(const uint8_t *p, uint32_t *out, size_t nwords) {{
    for (size_t i = 0; i < nwords; ++i) {{
        const uint8_t *q = p + i * 4;
        out[i] = ((uint32_t)q[0]) | ((uint32_t)q[1] << 8) | ((uint32_t)q[2] << 16) | ((uint32_t)q[3] << 24);
    }}
}}

#define QR(x, a, b, c, d) do {{ \\
    x[a] += x[b]; x[d] = rotl32(x[d] ^ x[a], 16); \\
    x[c] += x[d]; x[b] = rotl32(x[b] ^ x[c], 12); \\
    x[a] += x[b]; x[d] = rotl32(x[d] ^ x[a], 8);  \\
    x[c] += x[d]; x[b] = rotl32(x[b] ^ x[c], 7);  \\
}} while (0)

static void chacha20_block(const uint8_t key[32], uint32_t counter, const uint8_t nonce[12], uint8_t out[64]) {{
    uint32_t st[16];
    st[0] = 0x61707865u; st[1] = 0x3320646eu; st[2] = 0x79622d32u; st[3] = 0x6b206574u;
    load32_le_buf(key, st + 4, 8);
    st[12] = counter;
    load32_le_buf(nonce, st + 13, 3);
    uint32_t w[16];
    memcpy(w, st, sizeof(st));
    for (int i = 0; i < 10; ++i) {{
        QR(w, 0, 4, 8, 12); QR(w, 1, 5, 9, 13); QR(w, 2, 6, 10, 14); QR(w, 3, 7, 11, 15);
        QR(w, 0, 5, 10, 15); QR(w, 1, 6, 11, 12); QR(w, 2, 7, 8, 13); QR(w, 3, 4, 9, 14);
    }}
    for (int i = 0; i < 16; ++i) {{
        uint32_t v = w[i] + st[i];
        out[i * 4 + 0] = (uint8_t)(v & 0xffu);
        out[i * 4 + 1] = (uint8_t)((v >> 8) & 0xffu);
        out[i * 4 + 2] = (uint8_t)((v >> 16) & 0xffu);
        out[i * 4 + 3] = (uint8_t)((v >> 24) & 0xffu);
    }}
}}

static void chacha20_decrypt(const uint8_t *ct, size_t len, const uint8_t key[32], const uint8_t nonce[12], uint8_t *pt) {{
    uint8_t ks[64];
    uint32_t counter = 1u;
    size_t offset = 0u;
    while (offset < len) {{
        chacha20_block(key, counter++, nonce, ks);
        size_t chunk = (len - offset > 64u) ? 64u : (len - offset);
        for (size_t i = 0; i < chunk; ++i) {{
            pt[offset + i] = ct[offset + i] ^ ks[i];
        }}
        offset += chunk;
    }}
    memset(ks, 0, sizeof(ks));
}}

static void secure_zero(void *ptr, size_t len) {{
    volatile uint8_t *p = (volatile uint8_t *)ptr;
    while (len--) *p++ = 0;
}}

static int unpack_vault_payload(void) {{
    if (g_modules != NULL && g_ui_assets != NULL && g_boot_helper != NULL) {{
        return 0;
    }}
    uint8_t key[32];
    for (int i = 0; i < 32; ++i) key[i] = K_A[i] ^ K_B[i];

    uint8_t *zbuf = (uint8_t *)malloc(VAULT_CT_LEN);
    uint8_t *bootbuf = (uint8_t *)malloc(BOOT_CT_LEN);
    if (!zbuf || !bootbuf) {{
        secure_zero(key, sizeof(key));
        free(zbuf);
        free(bootbuf);
        PyErr_NoMemory();
        return -1;
    }}
    chacha20_decrypt(VAULT_CT, VAULT_CT_LEN, key, NONCE, zbuf);
    chacha20_decrypt(BOOT_CT, BOOT_CT_LEN, key, NONCE, bootbuf);
    secure_zero(key, sizeof(key));

    PyObject *zlib_mod = PyImport_ImportModule("zlib");
    PyObject *marshal_mod = PyImport_ImportModule("marshal");
    if (!zlib_mod || !marshal_mod) {{
        secure_zero(zbuf, VAULT_CT_LEN);
        secure_zero(bootbuf, BOOT_CT_LEN);
        free(zbuf);
        free(bootbuf);
        Py_XDECREF(zlib_mod);
        Py_XDECREF(marshal_mod);
        return -1;
    }}

    PyObject *zbytes = PyBytes_FromStringAndSize((const char *)zbuf, (Py_ssize_t)VAULT_CT_LEN);
    secure_zero(zbuf, VAULT_CT_LEN);
    free(zbuf);
    PyObject *raw_bytes = zbytes ? PyObject_CallMethod(zlib_mod, "decompress", "O", zbytes) : NULL;
    Py_XDECREF(zbytes);
    Py_DECREF(zlib_mod);

    PyObject *payload = raw_bytes ? PyObject_CallMethod(marshal_mod, "loads", "O", raw_bytes) : NULL;
    Py_XDECREF(raw_bytes);

    PyObject *bbytes = PyBytes_FromStringAndSize((const char *)bootbuf, (Py_ssize_t)BOOT_CT_LEN);
    secure_zero(bootbuf, BOOT_CT_LEN);
    free(bootbuf);
    PyObject *boot_code = bbytes ? PyObject_CallMethod(marshal_mod, "loads", "O", bbytes) : NULL;
    Py_XDECREF(bbytes);
    Py_DECREF(marshal_mod);

    if (!payload || !PyDict_Check(payload) || !boot_code) {{
        Py_XDECREF(payload);
        Py_XDECREF(boot_code);
        if (!PyErr_Occurred()) PyErr_SetString(PyExc_RuntimeError, "Corrupt encrypted vault payload.");
        return -1;
    }}

    PyObject *mods = PyDict_GetItemString(payload, "modules");
    PyObject *ui = PyDict_GetItemString(payload, "ui_assets");
    if (!mods || !PyDict_Check(mods) || !ui || !PyDict_Check(ui)) {{
        Py_DECREF(payload);
        Py_DECREF(boot_code);
        PyErr_SetString(PyExc_RuntimeError, "Invalid encrypted vault schema.");
        return -1;
    }}

    Py_INCREF(mods);
    Py_INCREF(ui);
    g_modules = mods;
    g_ui_assets = ui;
    Py_DECREF(payload);

    PyObject *ns = PyDict_New();
    if (!ns) {{
        Py_DECREF(boot_code);
        return -1;
    }}
    if (PyDict_SetItemString(ns, "__builtins__", PyEval_GetBuiltins()) < 0) {{
        Py_DECREF(ns);
        Py_DECREF(boot_code);
        return -1;
    }}
    PyObject *res = PyEval_EvalCode(boot_code, ns, ns);
    Py_DECREF(boot_code);
    if (!res) {{
        Py_DECREF(ns);
        return -1;
    }}
    Py_DECREF(res);
    PyObject *helper = PyDict_GetItemString(ns, "_install_and_boot");
    if (!helper || !PyCallable_Check(helper)) {{
        Py_DECREF(ns);
        PyErr_SetString(PyExc_RuntimeError, "Vault bootstrap function missing.");
        return -1;
    }}
    Py_INCREF(helper);
    g_boot_helper = helper;
    Py_DECREF(ns);
    return 0;
}}

static PyObject *vault_get_ui_asset(PyObject *self, PyObject *arg) {{
    (void)self;
    if (!g_ui_assets || !PyUnicode_Check(arg)) {{
        Py_RETURN_NONE;
    }}
    PyObject *item = PyDict_GetItem(g_ui_assets, arg);
    if (!item) {{
        Py_RETURN_NONE;
    }}
    Py_INCREF(item);
    return item;
}}

static PyObject *vault_install_finder(PyObject *self, PyObject *Py_UNUSED(ignored)) {{
    PyObject *file_obj = PyObject_GetAttrString(self, "__file__");
    if (!file_obj) return NULL;
    PyObject *ret = PyObject_CallFunctionObjArgs(g_boot_helper, g_modules, file_obj, Py_False, NULL);
    Py_DECREF(file_obj);
    return ret;
}}

static PyObject *vault_boot(PyObject *self, PyObject *Py_UNUSED(ignored)) {{
    PyObject *file_obj = PyObject_GetAttrString(self, "__file__");
    if (!file_obj) return NULL;
    PyObject *ret = PyObject_CallFunctionObjArgs(g_boot_helper, g_modules, file_obj, Py_True, NULL);
    Py_DECREF(file_obj);
    if (!ret) return NULL;
    Py_DECREF(ret);
    Py_RETURN_NONE;
}}

static PyMethodDef VaultMethods[] = {{
    {{"get_ui_asset", vault_get_ui_asset, METH_O, NULL}},
    {{"install_finder", vault_install_finder, METH_NOARGS, NULL}},
    {{"boot", vault_boot, METH_NOARGS, NULL}},
    {{NULL, NULL, 0, NULL}}
}};

static struct PyModuleDef VaultModule = {{
    PyModuleDef_HEAD_INIT,
    "_gf_vault",
    NULL,
    -1,
    VaultMethods
}};

PyMODINIT_FUNC PyInit__gf_vault(void) {{
    if (unpack_vault_payload() < 0) {{
        return NULL;
    }}
    return PyModule_Create(&VaultModule);
}}
"""


def compile_encrypted_vault(repo_root: Path, payload_dir: Path, build_dir: Path) -> Path:
    """Compile all GradeForge Python modules & UI assets into `_gf_vault.so` inside `payload_dir`."""
    import marshal

    modules = _collect_compiled_modules(repo_root)
    ui_assets = _collect_ui_assets(repo_root)
    raw_blob = marshal.dumps({"modules": modules, "ui_assets": ui_assets})
    compressed = zlib.compress(raw_blob, level=9)

    key = os.urandom(32)
    nonce = os.urandom(12)
    cipher = _chacha20_xor(compressed, key, nonce)

    c_source = _generate_vault_c(cipher, key, nonce)
    build_dir.mkdir(parents=True, exist_ok=True)
    payload_dir.mkdir(parents=True, exist_ok=True)

    c_path = build_dir / "_gf_vault.c"
    so_path = payload_dir / "_gf_vault.so"
    c_path.write_text(c_source, encoding="utf-8")

    cc_bin = shutil.which("clang") or shutil.which("cc") or shutil.which("gcc") or "/usr/bin/cc"
    strip_bin = shutil.which("strip")
    inc_dir = _find_python_include_dir()

    if sys.platform == "darwin":
        link_flags = ["-bundle", "-undefined", "dynamic_lookup"]
        strip_flags = ["-x"]
        bin_kind = "Mach-O"
    else:
        link_flags = ["-shared", "-fPIC"]
        strip_flags = ["--strip-unneeded"]
        bin_kind = "ELF"

    subprocess.run(
        [
            cc_bin,
            "-O3",
            "-fvisibility=hidden",
            *link_flags,
            f"-I{inc_dir}",
            str(c_path),
            "-o",
            str(so_path),
        ],
        check=True,
    )
    if strip_bin:
        subprocess.run([strip_bin, *strip_flags, str(so_path)], check=True)
    so_path.chmod(0o755)
    try:
        c_path.unlink()
    except OSError:
        pass
    print(f"Compiled encrypted {bin_kind} vault: {so_path} ({so_path.stat().st_size // 1024} KB, {len(modules)} modules, {len(ui_assets)} UI assets)")
    return so_path
