import ast
import linecache
import sys

import pytest

from executing import Source
from executing._utils import CodeKey
from executing.executing import (
    SentinelNodeFinder,
    assert_linenos,
    get_instructions,
    sentinel,
)


def test_assert_linenos_multiline():
    code = """assert (True
)
x = 1
assert (
    1 == 1
), (
    "msg"
)
"""
    tree = ast.parse(code)
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            child.parent = node

    linenos = set(assert_linenos(tree))
    assert linenos == {1, 2, 4, 5, 6, 7, 8}


def test_sentinel_compile_instructions_includes_pytest_module_imports():
    src = """from executing import Source
import inspect

node = Source.executing(inspect.currentframe()).node
"""
    tree = ast.parse(src)
    from _pytest.assertion.rewrite import rewrite_asserts

    rewrite_asserts(tree, src.encode(), "<test_pytest_module_imports>")
    ast.fix_missing_locations(tree)
    code = compile(tree, "<test_pytest_module_imports>", "exec")

    source = Source("<test_pytest_module_imports>", src.splitlines(True))
    finder = SentinelNodeFinder.__new__(SentinelNodeFinder)
    finder.tree = source.tree
    finder.code = code
    finder.is_pytest = True
    finder.ignore_linenos = frozenset()

    compiled = finder.compile_instructions()
    stored_names = [inst.argval for inst in compiled if inst.opname == "STORE_NAME"]
    assert "@py_builtins" in stored_names
    assert "@pytest_ar" in stored_names


def test_sentinel_matching_nodes_copies_location():
    src = """assert True
def f():
    return len([1, 2])
"""
    filename = "<test_sentinel_copy_location>"
    source = Source(filename, src.splitlines(True))
    fn_node = source.tree.body[1]
    call_node = fn_node.body[0].value

    finder = SentinelNodeFinder.__new__(SentinelNodeFinder)
    finder.tree = source.tree
    finder.is_pytest = True
    finder.ignore_linenos = frozenset(assert_linenos(source.tree))
    dummy_inst = object()
    finder.instruction = dummy_inst
    finder.get_original_clean_instructions = lambda: [dummy_inst]

    captured = []

    def capture_compile():
        captured.append(fn_node.body[0].value)
        return []

    finder.compile_instructions = capture_compile

    assert list(finder.matching_nodes({call_node})) == []
    assert fn_node.body[0].value is call_node
    assert len(captured) == 1
    replacement = captured[0]
    assert isinstance(replacement, ast.BinOp)
    assert replacement.lineno == call_node.lineno == 3
    assert replacement.right.lineno == 3


@pytest.mark.skipif(
    sys.version_info >= (3, 11),
    reason="SentinelNodeFinder is only used for Python < 3.11",
)
def test_sentinel_matching_nodes_ignores_assert_on_line_1():
    src = """assert True
def f():
    return len([1, 2])
"""
    filename = "<test_sentinel_line1_assert>"
    source = Source(filename, src.splitlines(True))
    code = compile(src, filename, "exec")

    finder = SentinelNodeFinder.__new__(SentinelNodeFinder)
    finder.tree = source.tree
    finder.is_pytest = True
    finder.ignore_linenos = frozenset(assert_linenos(source.tree))

    fn_node = source.tree.body[1]
    fn_code = next(c for c in code.co_consts if isinstance(c, type(code)))
    finder.code = fn_code
    orig = finder.clean_instructions(fn_code)
    call_inst = next(inst for inst in orig if inst.opname == "CALL_FUNCTION")
    finder.instruction = call_inst

    recorded = []
    orig_compile = finder.compile_instructions

    def capture_compile():
        insts = orig_compile()
        recorded.extend(insts)
        return insts

    finder.compile_instructions = capture_compile

    call_node = fn_node.body[0].value
    matches = list(finder.matching_nodes({call_node}))

    assert any(inst.argval == sentinel and inst.lineno == 3 for inst in recorded)
    assert matches == [call_node]


@pytest.mark.skipif(
    sys.version_info >= (3, 11),
    reason="SentinelNodeFinder is only used for Python < 3.11",
)
def test_pytest_rewritten_module_and_multiline_assert_end_to_end():
    from _pytest.assertion.rewrite import rewrite_asserts

    cases = [
        """from executing import Source
import inspect

r_module = Source.executing(inspect.currentframe()).node

def test_icecream_bug():
    r = Source.executing(inspect.currentframe()).node

    assert (True  # this linebreak is important
    )

    1  # this is also important
    return r
""",
        '''"""module docstring"""
from __future__ import annotations
from executing import Source
import inspect

r_module = Source.executing(inspect.currentframe()).node

assert (
    True
), (
    "msg"
)

r_after = Source.executing(inspect.currentframe()).node
''',
        """assert (
    True
)
from executing import Source
import inspect

r_module = Source.executing(inspect.currentframe()).node
""",
    ]

    for idx, src in enumerate(cases):
        filename = f"<test_issue_61_{idx}>"
        tree = ast.parse(src)
        rewrite_asserts(tree, src.encode(), filename)
        ast.fix_missing_locations(tree)
        linecache.cache[filename] = (len(src), None, src.splitlines(True), filename)
        code = compile(tree, filename, "exec")
        assert any(
            inst.opname != "LOAD_CONST"
            and isinstance(inst.argval, str)
            and inst.argval.startswith("@py")
            for inst in get_instructions(CodeKey(code))
        )
        ns = {}
        exec(code, ns)
        for key, value in ns.items():
            if key.startswith("r_"):
                assert isinstance(value, ast.Call), (idx, key, value)
            elif key.startswith("test_") and callable(value):
                assert isinstance(value(), ast.Call), (idx, key)
