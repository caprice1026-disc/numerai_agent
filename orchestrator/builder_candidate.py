"""Builderが作る合成実験コードの許可範囲を構文木で検査する。"""

import ast


def validate_candidate(source):
    if not isinstance(source, bytes) or not source or len(source) > 4096:
        raise ValueError("candidate must be a small UTF-8 source file")
    try:
        tree = ast.parse(source.decode("utf-8"), filename="candidate.py")
    except (UnicodeError, SyntaxError, ValueError) as exc:
        raise ValueError("candidate is not valid UTF-8 Python") from exc
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.FunctionDef):
        raise ValueError("candidate must define only model_parameters")
    function = tree.body[0]
    args = function.args
    if (function.name != "model_parameters" or function.decorator_list or function.returns is not None
            or function.type_comment is not None or args.posonlyargs or args.args or args.kwonlyargs
            or args.vararg is not None or args.kwarg is not None or args.defaults or args.kw_defaults
            or len(function.body) != 1 or not isinstance(function.body[0], ast.Return)):
        raise ValueError("candidate must be a zero-argument literal-return function")
    try:
        parameters = ast.literal_eval(function.body[0].value)
    except (ValueError, TypeError, SyntaxError) as exc:
        raise ValueError("candidate settings must be literal") from exc
    if (not isinstance(parameters, dict) or set(parameters) != {"num_leaves"}
            or type(parameters["num_leaves"]) is not int or parameters["num_leaves"] not in (7, 15, 31)):
        raise ValueError("candidate changes settings outside the permitted range")
    return parameters
