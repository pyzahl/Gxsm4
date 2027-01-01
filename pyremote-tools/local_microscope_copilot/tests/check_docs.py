"""Check the documentation against the code (no instrument access, nothing is changed).

1. Docstrings: every module, class and function has one; functions name all parameters under "Args:" and have "Returns:"
   when they return something. Test classes and functions are not checked.
2. Code references: every \\coderef{file}{symbols} in the slides and the manual names an existing file and symbols.

    .venv/bin/python tests/check_docs.py        exit code 1 if something is missing"""
import ast
import glob
import os
import re
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODE = ["*.py", "copilot_agent/**/*.py", "recognition/**/*.py", "afm_quality/*.py", "slides/*.py", "tests/*.py"]
TEXT = ["slides/*.tex", "docs/manual/*.tex"]


def files(patterns):
    """Files below the project folder.

    Args:
        patterns (list[str]): glob patterns relative to it.

    Returns:
        list[str]: relative paths, sorted.
    """
    return sorted({f for p in patterns for f in glob.glob(p, root_dir=HERE, recursive=True)})


def doc_problems(path):
    """Missing docstrings and parameter descriptions of one Python file.

    Args:
        path (str): relative path.

    Returns:
        list[str]: one line per problem.
    """
    with open(os.path.join(HERE, path)) as f:
        tree = ast.parse(f.read())
    out = [] if ast.get_docstring(tree) else [f"{path}: module has no docstring"]
    for n in ast.walk(tree):
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        d, where = ast.get_docstring(n), f"{path}:{n.lineno} {n.name}"
        if not d:
            out.append(f"{where}: no docstring")
        elif not isinstance(n, ast.ClassDef):
            a = [x.arg for x in n.args.posonlyargs + n.args.args + n.args.kwonlyargs if x.arg not in ("self", "cls")]
            miss = [x for x in a if not re.search(rf"\b{re.escape(x)}\b", d)]
            if a and ("Args" not in d or miss):
                out.append(f"{where}: parameters not described {miss or a}")
            if any(isinstance(x, ast.Return) and x.value is not None for x in ast.walk(n)) and not re.search("Returns|Yields", d):
                out.append(f"{where}: no Returns")
    return out


def symbols(path):
    """Names defined in a Python file: functions, classes, methods and module constants.

    Args:
        path (str): relative path.

    Returns:
        set[str]: names.
    """
    with open(os.path.join(HERE, path)) as f:
        tree = ast.parse(f.read())
    out = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
    for n in tree.body:
        for t in getattr(n, "targets", []):
            out |= {x.id for x in ast.walk(t) if isinstance(x, ast.Name)}
    return out


def ref_problems(path):
    """Code references of one LaTeX file that do not exist.

    Args:
        path (str): relative path.

    Returns:
        tuple[int, list[str]]: number of references, one line per problem.
    """
    with open(os.path.join(HERE, path)) as f:
        refs = re.findall(r"^(?!\s*(?:%|\\newcommand)).*?\\coderef\{([^}#]+)\}\{([^}#]*)\}|\\coderef\{([^}#]+)\}\{([^}#]*)\}", f.read(), re.M)
    out = []
    refs = [(a or c, b or d) for a, b, c, d in refs]
    for name, syms in refs:
        if not os.path.exists(os.path.join(HERE, name)):
            out.append(f"{path}: {name} does not exist")
            continue
        want = [s.strip() for s in syms.split(",") if s.strip()]
        have = symbols(name) if want else set()
        out += [f"{path}: {name} has no {s}" for s in want if s not in have]
    return len(refs), out


def main():
    """Run both checks and print the problems.

    Returns:
        int: number of problems.
    """
    py = [f for f in files(CODE) if not os.path.basename(f).startswith("test_") and "/data/" not in f]
    bad = [p for f in py for p in doc_problems(f)]
    n = 0
    for f in files(TEXT):
        k, p = ref_problems(f)
        n, bad = n + k, bad + p
    print("\n".join(bad))
    print(f"{len(py)} Python files, {n} code references, {len(bad)} problems")
    return len(bad)


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
