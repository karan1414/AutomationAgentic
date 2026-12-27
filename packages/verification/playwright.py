"""Read the supported literal Playwright syntax without executing repository code."""


def children(node):
    return [child for child in node.named_children if child.type != "comment"] if node else []


def spelling(node):
    return node.text.decode() if node else ""


def literal(node):
    if (
        node
        and node.type == "string"
        and all(part.type == "string_fragment" for part in children(node))
    ):
        return spelling(node)[1:-1]
    return None


def member(node):
    if node and node.type == "member_expression" and not node.child_by_field_name("optional_chain"):
        return node.child_by_field_name("object"), spelling(node.child_by_field_name("property"))
    return None, ""


def arguments(node):
    return children(node.child_by_field_name("arguments"))


def options(node, allowed):
    if node.type != "object":
        return None
    result = {}
    for prop in children(node):
        if prop.type != "pair":
            return None
        key = prop.child_by_field_name("key")
        name = literal(key) if key.type == "string" else spelling(key)
        if name not in allowed or name in result:
            return None
        result[name] = prop.child_by_field_name("value")
    return result


def locator(node, receiver):
    if not node or node.type != "call_expression" or node.child_by_field_name("optional_chain"):
        return None
    obj, method = member(node.child_by_field_name("function"))
    if not receiver(obj):
        return None
    args = arguments(node)
    if len(args) not in (1, 2) or literal(args[0]) is None:
        return None
    label = literal(args[0])
    if method == "getByRole" and len(args) == 1:
        return label, None
    if len(args) != 2 or method not in ("getByRole", "getByText"):
        return None
    props = options(args[1], {"name", "exact"} if method == "getByRole" else {"exact"})
    if not props or spelling(props.get("exact")) != "true":
        return None
    if method == "getByText":
        return "", label
    name = literal(props.get("name"))
    return (label, name) if name is not None else None
