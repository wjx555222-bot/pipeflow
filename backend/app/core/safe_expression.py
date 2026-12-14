"""Small bounded expression language. No Python eval, calls or attribute access."""
import ast
import math
import operator
from functools import lru_cache

OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
       ast.Div: operator.truediv, ast.Mod: operator.mod, ast.FloorDiv: operator.floordiv}
COMPARE = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
           ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
           ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b}

def validate_expression(expression: str) -> ast.Expression:
    """Check the bounded language without executing it or needing runtime input."""
    if not isinstance(expression, str) or len(expression) > 1000:
        raise ValueError("Expression must be text of at most 1000 characters")
    return _validated_tree(expression)


@lru_cache(maxsize=128)
def _validated_tree(expression: str) -> ast.Expression:
    # Only syntax trees are reused. Evaluation reads the tree without mutating it;
    # variables and results remain specific to each row and never enter this cache.
    tree = ast.parse(expression, mode="eval")
    nodes = list(ast.walk(tree))
    if len(nodes) > 100:
        raise ValueError("Expression too complex")
    allowed = {ast.Expression, ast.Constant, ast.Name, ast.Load, ast.Subscript,
               ast.List, ast.Tuple, ast.UnaryOp, ast.Not, ast.USub, ast.UAdd,
               ast.BinOp, ast.BoolOp, ast.And, ast.Or, ast.Compare, *OPS, *COMPARE}
    for node in nodes:
        if type(node) not in allowed:
            raise ValueError("Unsupported expression; calls and attribute access are disabled")
        if isinstance(node, ast.Constant):
            value = node.value
            if not isinstance(value, (str, int, float, bool, type(None))):
                raise ValueError("Unsupported constant")
            if isinstance(value, int) and value.bit_length() > 1024:
                raise ValueError("Number too large")
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError("Number is not finite")
    return tree


def evaluate(expression: str, variables: dict | None = None):
    tree = validate_expression(expression)
    variables = variables or {}

    def bounded(value):
        if isinstance(value, (str, list, tuple, dict)) and len(value) > 10000:
            raise ValueError("Value too large")
        if isinstance(value, int) and value.bit_length() > 1024:
            raise ValueError("Number too large")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Number is not finite")
        return value

    def visit(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, int, float, bool, type(None))):
            return bounded(node.value)
        if isinstance(node, ast.Name) and node.id in variables:
            return bounded(variables[node.id])
        if isinstance(node, ast.Subscript):
            value, key = visit(node.value), visit(node.slice)
            if type(value) not in (dict, list, tuple, str):
                raise ValueError("Only data containers can be indexed")
            return bounded(value[key])
        if isinstance(node, (ast.List, ast.Tuple)):
            return [visit(item) for item in node.elts]
        if isinstance(node, ast.UnaryOp):
            value = visit(node.operand)
            if isinstance(node.op, ast.Not):
                return not value
            if type(value) in (int, float) and isinstance(node.op, (ast.USub, ast.UAdd)):
                return bounded(-value if isinstance(node.op, ast.USub) else value)
        if isinstance(node, ast.BinOp) and type(node.op) in OPS:
            left, right = visit(node.left), visit(node.right)
            if type(left) not in (int, float) or type(right) not in (int, float):
                raise ValueError("Arithmetic requires numbers")
            return bounded(OPS[type(node.op)](left, right))
        if isinstance(node, ast.BoolOp):
            for item in node.values:
                result = visit(item)
                if isinstance(node.op, ast.And) and not result:
                    return False
                if isinstance(node.op, ast.Or) and result:
                    return True
            return bool(result)
        if isinstance(node, ast.Compare):
            left = visit(node.left)
            for op, other in zip(node.ops, node.comparators):
                if type(op) not in COMPARE:
                    raise ValueError("Unsupported comparison")
                right = visit(other)
                if not COMPARE[type(op)](left, right):
                    return False
                left = right
            return True
        raise ValueError("Unsupported expression; calls and attribute access are disabled")

    return visit(tree.body)
