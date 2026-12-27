"""Trace simple immutable locators back to the actual Playwright page."""

from pathlib import PurePosixPath
from posixpath import normpath

from tree_sitter import Parser

from packages.core.safety import safe_path

from .playwright import arguments, children, literal, locator, member, spelling
from .source import LANGUAGE


def field(node, name):
    return node.child_by_field_name(name) if node else None


def has_token(node, token):
    return any(child.type == token for child in node.children)


def named(nodes, name):
    return [node for node in nodes if spelling(field(node, "name")) == name]


def const_value(block, reference, name):
    # Only straight-line const declarations in the same block. Do not follow
    # outer scopes, destructuring, assignments or a declaration after the assert.
    declarations = [
        (statement, declaration)
        for statement in children(block)
        if statement.type == "lexical_declaration"
        for declaration in named(children(statement), name)
    ]
    if len(declarations) == 1:
        statement, declaration = declarations[0]
        if has_token(statement, "const") and declaration.end_byte <= reference.start_byte:
            return field(declaration, "value")
    return None


def local_class(root, name, *, exported=False):
    declarations = [
        field(node, "declaration") if node.type == "export_statement" else node
        for node in children(root)
        if not exported or node.type == "export_statement"
    ]
    matches = [
        node
        for node in declarations
        if node
        and node.type == "class_declaration"
        and spelling(field(node, "name")) == name
        and not any(child.type == "class_heritage" for child in children(node))
    ]
    return matches[0] if len(matches) == 1 else None


class LocatorTrace:
    def __init__(self, snapshot, files):
        self.snapshot = snapshot
        self.files = files
        self.modules = {}

    def module(self, spec, path):
        if not path or not path.startswith(("./", "../")):
            return None
        relative = normpath(str(PurePosixPath(spec).parent / path))
        if relative.startswith("../") or relative in {".", ".."}:
            return None
        choices = (
            [relative] if relative.endswith(".ts") else [relative + ".ts", relative + "/index.ts"]
        )
        if any(part in {".git", "node_modules"} for part in PurePosixPath(relative).parts):
            return None
        if relative not in self.modules:
            matches = []
            for name in choices:
                rel = safe_path(name)
                text = self.files.get(name)
                if text is None and self.snapshot:
                    original = self.snapshot.root / rel
                    if (
                        original.is_file()
                        and not original.is_symlink()
                        and original.resolve().is_relative_to(self.snapshot.root.resolve())
                        and original.stat().st_size <= 128_000
                    ):
                        try:
                            text = original.read_text()
                        except (OSError, UnicodeError):
                            continue
                if text is not None and len(text) <= 128_000:
                    matches.append(Parser(LANGUAGE).parse(text.encode()).root_node)
            self.modules[relative] = (
                matches[0] if len(matches) == 1 and not matches[0].has_error else None
            )
        return self.modules[relative]

    def class_for(self, tree, spec, name):
        imports = []
        for statement in children(tree):
            if statement.type != "import_statement":
                continue
            source = literal(field(statement, "source"))
            for clause in children(statement):
                if clause.type != "import_clause":
                    continue
                for group in children(clause):
                    if group.type == "identifier" and spelling(group) == name:
                        imports.append((source, None))
                    elif group.type == "named_imports":
                        for item in children(group):
                            symbol = field(item, "name")
                            if spelling(field(item, "alias") or symbol) == name:
                                imports.append((source, spelling(symbol)))
        if not imports:
            return local_class(tree, name)
        if len(imports) != 1:
            return None
        source, symbol = imports[0]
        module = self.module(spec, source)
        if symbol:
            return local_class(module, symbol, exported=True)
        defaults = [
            field(node, "declaration")
            for node in children(module)
            if node.type == "export_statement" and has_token(node, "default")
        ]
        if len(defaults) == 1 and defaults[0] and defaults[0].type == "class_declaration":
            if not any(child.type == "class_heritage" for child in children(defaults[0])):
                return defaults[0]
        return None

    def resolve(self, node, assertion, tree, spec):
        def page(obj):
            return obj is not None and obj.type == "identifier" and spelling(obj) == "page"

        result = locator(node, page)
        if result:
            return result

        # Restrict object tracing to an assertion in the test callback body;
        # the test's Playwright page cannot be replaced by an outer binding.
        block = assertion.parent.parent.parent
        callback = block.parent if block.type == "statement_block" else None
        if not callback or callback.type not in ("arrow_function", "function_expression"):
            return None
        if not bound_page(callback):
            return None
        for _ in range(8):
            if not node or node.type != "identifier":
                break
            node = const_value(block, node, spelling(node))
            result = locator(node, page)
            if result:
                return result
        obj, property_name = member(node)
        if not obj or obj.type != "identifier":
            return None
        instance = const_value(block, obj, spelling(obj))
        if not instance or instance.type != "new_expression":
            return None
        args = arguments(instance)
        constructor = field(instance, "constructor")
        if (
            len(args) != 1
            or not page(args[0])
            or not constructor
            or constructor.type != "identifier"
        ):
            return None
        # A local variable with the class name could shadow the imported binding.
        class_name = spelling(constructor)
        if any(named(children(stmt), class_name) for stmt in children(block)):
            return None
        definition = self.class_for(tree, spec, class_name)
        return class_locator(definition, property_name)


def bound_page(callback):
    parameters = children(field(callback, "parameters"))
    if not parameters:
        return False
    pattern = field(parameters[0], "pattern")
    return bool(
        pattern
        and pattern.type == "object_pattern"
        and any(
            child.type == "shorthand_property_identifier_pattern" and spelling(child) == "page"
            for child in children(pattern)
        )
    )


def assigned_in_constructor(body, name):
    values = []
    for stmt in children(body):
        expressions = children(stmt)
        if stmt.type != "expression_statement" or len(expressions) != 1:
            continue
        assignment = expressions[0]
        obj, attr = member(field(assignment, "left"))
        if assignment.type == "assignment_expression" and spelling(obj) == "this" and attr == name:
            values.append(field(assignment, "right"))
    return values[0] if len(values) == 1 else None


def writes_to(members, name):
    pending = list(members)
    count = 0
    while pending:
        node = pending.pop()
        pending.extend(children(node))
        if node.type in {
            "assignment_expression",
            "augmented_assignment_expression",
            "update_expression",
        }:
            obj, attr = member(field(node, "left") or field(node, "argument"))
            if spelling(obj) == "this" and attr == name:
                count += 1
    return count


def class_locator(definition, name):
    members = children(field(definition, "body"))
    constructors = named(members, "constructor")
    properties = named(members, name)
    if len(constructors) != 1 or len(properties) != 1:
        return None
    constructor = constructors[0]
    parameters = children(field(constructor, "parameters"))
    body = field(constructor, "body")
    if len(parameters) != 1 or not body:
        return None
    parameter = field(parameters[0], "pattern")
    if not parameter or parameter.type != "identifier":
        return None
    parameter_name = spelling(parameter)
    is_parameter_property = has_token(parameters[0], "readonly")
    pages = named(members, "page")
    verified_page = (
        parameter_name == "page"
        and is_parameter_property
        and not pages
        and writes_to(members, "page") == 0
        or len(pages) == 1
        and has_token(pages[0], "readonly")
        and writes_to(members, "page") == 1
        and spelling(assigned_in_constructor(body, "page")) == parameter_name
    )

    def receiver(obj):
        parent, attr = member(obj)
        return verified_page and spelling(parent) == "this" and attr == "page"

    prop = properties[0]
    if (
        prop.type == "public_field_definition"
        and has_token(prop, "readonly")
        and not has_token(prop, "static")
    ):
        initializer = field(prop, "value")
        if initializer:
            return locator(initializer, receiver) if writes_to(members, name) == 0 else None
        assigned = assigned_in_constructor(body, name)
        if writes_to(members, name) == 1:
            return locator(assigned, lambda obj: receiver(obj) or spelling(obj) == parameter_name)
    if prop.type == "method_definition" and has_token(prop, "get"):
        statements = children(field(prop, "body"))
        if len(statements) == 1 and statements[0].type == "return_statement":
            expressions = children(statements[0])
            if len(expressions) == 1:
                return locator(expressions[0], receiver)
    return None
