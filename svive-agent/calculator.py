"""Evaluate a bounded arithmetic expression through an AST allow list."""

import ast
import math
import operator

BINARY = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod,
}
UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def bounded(value):
    if type(value) not in (float, int) or not math.isfinite(value) or abs(value) > 1e100:
        raise ValueError("Math results must be real, finite and within ±1e100.")
    return value


def evaluate(node):
    if isinstance(node, ast.Constant):
        return bounded(node.value)
    if isinstance(node, ast.UnaryOp) and type(node.op) in UNARY:
        return bounded(UNARY[type(node.op)](evaluate(node.operand)))
    if isinstance(node, ast.BinOp) and type(node.op) in BINARY:
        left, right = evaluate(node.left), evaluate(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 100:
            raise ValueError("Exponent magnitude must be at most 100.")
        return bounded(BINARY[type(node.op)](left, right))
    if (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        and node.func.id == "round" and not node.keywords and 1 <= len(node.args) <= 2
    ):
        args = [evaluate(arg) for arg in node.args]
        if len(args) == 2 and (type(args[1]) is not int or abs(args[1]) > 100):
            raise ValueError("round precision must be an integer between -100 and 100.")
        return bounded(round(*args))
    raise ValueError("Use numbers, arithmetic operators, parentheses, and round().")


def calculate(expression):
    if not isinstance(expression, str) or not expression.strip() or len(expression) > 512:
        raise ValueError("Expression must contain 1 to 512 characters.")
    try:
        tree = ast.parse(expression.strip(), mode="eval")
        return {"expression": expression, "result": evaluate(tree.body)}
    except SyntaxError as exc:
        raise ValueError("Invalid arithmetic expression.") from exc
    except ZeroDivisionError as exc:
        raise ValueError("Division or modulo by zero.") from exc
    except OverflowError as exc:
        raise ValueError("Arithmetic result is too large.") from exc
