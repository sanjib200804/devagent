"""Tree-sitter & AST-based polyglot code intelligence parser with content-hash caching."""

from __future__ import annotations

import ast
import hashlib
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

import tree_sitter_go as ts_go
import tree_sitter_javascript as ts_js
import tree_sitter_rust as ts_rust
import tree_sitter_typescript as ts_ts
from tree_sitter import Language, Node, Parser

MAX_PARSE_BYTES = 1_000_000
MAX_CACHE_ENTRIES = 256


@dataclass
class ParsedSymbol:
    name: str
    kind: str
    file_path: str
    start_line: int
    end_line: int
    exported: bool = False
    parent_scope: str | None = None
    signature: str | None = None


@dataclass
class ParsedImport:
    source: str
    kind: str
    specifiers: list[str] = field(default_factory=list)


@dataclass
class ParseResult:
    symbols: list[ParsedSymbol]
    imports: list[ParsedImport]


class ParserRegistry:
    """Reusable syntax-aware parser registry with SHA-256 content-hash caching."""

    def __init__(self) -> None:
        self._parsers: dict[str, Parser] = {}
        self._cache: OrderedDict[tuple[str, str], ParseResult] = OrderedDict()

    @staticmethod
    def detect_language(path: Path) -> str | None:
        ext = path.suffix.lower()
        return {
            ".py": "python",
            ".js": "javascript",
            ".jsx": "javascript",
            ".mjs": "javascript",
            ".cjs": "javascript",
            ".ts": "typescript",
            ".mts": "typescript",
            ".tsx": "tsx",
            ".go": "go",
            ".rs": "rust",
        }.get(ext)

    def _get_parser(self, lang: str) -> Parser | None:
        if lang in self._parsers:
            return self._parsers[lang]
        lang_obj: Language | None = None
        if lang == "javascript":
            lang_obj = Language(ts_js.language())
        elif lang == "typescript":
            lang_obj = Language(ts_ts.language_typescript())
        elif lang == "tsx":
            lang_obj = Language(ts_ts.language_tsx())
        elif lang == "go":
            lang_obj = Language(ts_go.language())
        elif lang == "rust":
            lang_obj = Language(ts_rust.language())
        if lang_obj is None:
            return None
        parser = Parser(lang_obj)
        self._parsers[lang] = parser
        return parser

    def parse_file(self, path: Path, content: str | None = None) -> ParseResult:
        if content is None:
            content = path.read_text(encoding="utf-8", errors="replace")
        if len(content.encode("utf-8", errors="ignore")) > MAX_PARSE_BYTES:
            return ParseResult(symbols=[], imports=[])

        digest = hashlib.sha256(content.encode("utf-8", errors="ignore")).hexdigest()
        cache_key = (str(path), digest)
        if cache_key in self._cache:
            self._cache.move_to_end(cache_key)
            return self._cache[cache_key]

        lang = self.detect_language(path)
        if lang == "python":
            res = self._parse_python(path, content)
        elif lang in {"javascript", "typescript", "tsx"}:
            res = self._parse_jsts(path, content, lang)
        elif lang == "go":
            res = self._parse_go(path, content)
        elif lang == "rust":
            res = self._parse_rust(path, content)
        else:
            res = ParseResult(symbols=[], imports=[])

        self._cache[cache_key] = res
        if len(self._cache) > MAX_CACHE_ENTRIES:
            self._cache.popitem(last=False)
        return res

    @staticmethod
    def _node_text(node: Node, src: bytes) -> str:
        return src[node.start_byte : node.end_byte].decode("utf-8", errors="replace")

    @staticmethod
    def _strip_quotes(text: str) -> str:
        if len(text) >= 2 and text[0] in ("'", '"', "`") and text[-1] == text[0]:
            return text[1:-1]
        return text

    def _parse_python(self, path: Path, content: str) -> ParseResult:
        symbols: list[ParsedSymbol] = []
        imports: list[ParsedImport] = []
        try:
            tree = ast.parse(content)
        except SyntaxError:
            return ParseResult(symbols=[], imports=[])

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.append(ParsedImport(source=alias.name, kind="python"))
            elif isinstance(node, ast.ImportFrom) and node.module:
                specs = [a.name for a in node.names]
                imports.append(ParsedImport(source=node.module, kind="python", specifiers=specs))

        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                symbols.append(
                    ParsedSymbol(
                        name=node.name,
                        kind="class",
                        file_path=str(path),
                        start_line=node.lineno,
                        end_line=node.end_lineno or node.lineno,
                    )
                )
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                symbols.append(
                    ParsedSymbol(
                        name=node.name,
                        kind="function",
                        file_path=str(path),
                        start_line=node.lineno,
                        end_line=node.end_lineno or node.lineno,
                    )
                )
        return ParseResult(symbols=symbols, imports=imports)

    def _parse_jsts(self, path: Path, content: str, lang: str) -> ParseResult:
        parser = self._get_parser(lang)
        if parser is None:
            return ParseResult(symbols=[], imports=[])
        src = content.encode("utf-8", errors="replace")
        tree = parser.parse(src)
        symbols: list[ParsedSymbol] = []
        imports: list[ParsedImport] = []

        def walk(node: Node, parent_scope: str | None = None, exported: bool = False) -> None:
            ntype = node.type

            if ntype == "export_statement":
                source_node = node.child_by_field_name("source")
                if source_node is not None:
                    imports.append(
                        ParsedImport(
                            source=self._strip_quotes(self._node_text(source_node, src)),
                            kind="reexport",
                        )
                    )
                for child in node.children:
                    walk(child, parent_scope=parent_scope, exported=True)
                return

            if ntype == "import_statement":
                source_node = node.child_by_field_name("source")
                if source_node is not None:
                    txt = self._node_text(node, src)
                    kind = "type_import" if txt.startswith("import type") else "es_import"
                    imports.append(
                        ParsedImport(
                            source=self._strip_quotes(self._node_text(source_node, src)),
                            kind=kind,
                        )
                    )
                return

            if ntype == "call_expression":
                fn_node = node.child_by_field_name("function")
                args_node = node.child_by_field_name("arguments")
                if fn_node is not None and args_node is not None:
                    fn_name = self._node_text(fn_node, src)
                    if fn_name in ("require", "import"):
                        for arg in args_node.named_children:
                            if arg.type == "string":
                                imports.append(
                                    ParsedImport(
                                        source=self._strip_quotes(self._node_text(arg, src)),
                                        kind="require" if fn_name == "require" else "dynamic_import",
                                    )
                                )

            sym_kind_map = {
                "function_declaration": "function",
                "generator_function_declaration": "function",
                "class_declaration": "class",
                "interface_declaration": "interface",
                "type_alias_declaration": "type",
                "enum_declaration": "enum",
                "method_definition": "method",
                "internal_module": "namespace",
            }
            if ntype in sym_kind_map:
                name_node = node.child_by_field_name("name")
                if name_node is not None:
                    name = self._node_text(name_node, src)
                    symbols.append(
                        ParsedSymbol(
                            name=name,
                            kind=sym_kind_map[ntype],
                            file_path=str(path),
                            start_line=node.start_point[0] + 1,
                            end_line=node.end_point[0] + 1,
                            exported=exported,
                            parent_scope=parent_scope,
                        )
                    )
                    for child in node.children:
                        walk(child, parent_scope=name, exported=False)
                    return

            if ntype == "variable_declarator":
                name_node = node.child_by_field_name("name")
                val_node = node.child_by_field_name("value")
                if (
                    name_node is not None
                    and val_node is not None
                    and val_node.type in ("arrow_function", "function_expression")
                ):
                    name = self._node_text(name_node, src)
                    symbols.append(
                        ParsedSymbol(
                            name=name,
                            kind="function",
                            file_path=str(path),
                            start_line=node.start_point[0] + 1,
                            end_line=node.end_point[0] + 1,
                            exported=exported,
                            parent_scope=parent_scope,
                        )
                    )

            for child in node.children:
                walk(child, parent_scope=parent_scope, exported=exported and ntype == "lexical_declaration")

        walk(tree.root_node)
        return ParseResult(symbols=symbols, imports=imports)

    def _parse_go(self, path: Path, content: str) -> ParseResult:
        parser = self._get_parser("go")
        if parser is None:
            return ParseResult(symbols=[], imports=[])
        src = content.encode("utf-8", errors="replace")
        tree = parser.parse(src)
        symbols: list[ParsedSymbol] = []
        imports: list[ParsedImport] = []

        def walk(node: Node) -> None:
            if node.type == "import_spec":
                path_node = node.child_by_field_name("path")
                if path_node is not None:
                    imports.append(
                        ParsedImport(
                            source=self._strip_quotes(self._node_text(path_node, src)),
                            kind="go",
                        )
                    )
            elif node.type in ("function_declaration", "method_declaration"):
                name_node = node.child_by_field_name("name")
                if name_node is not None:
                    symbols.append(
                        ParsedSymbol(
                            name=self._node_text(name_node, src),
                            kind="function" if node.type == "function_declaration" else "method",
                            file_path=str(path),
                            start_line=node.start_point[0] + 1,
                            end_line=node.end_point[0] + 1,
                        )
                    )
            elif node.type == "type_spec":
                name_node = node.child_by_field_name("name")
                if name_node is not None:
                    symbols.append(
                        ParsedSymbol(
                            name=self._node_text(name_node, src),
                            kind="type",
                            file_path=str(path),
                            start_line=node.start_point[0] + 1,
                            end_line=node.end_point[0] + 1,
                        )
                    )
            for child in node.children:
                walk(child)

        walk(tree.root_node)
        return ParseResult(symbols=symbols, imports=imports)

    def _parse_rust(self, path: Path, content: str) -> ParseResult:
        parser = self._get_parser("rust")
        if parser is None:
            return ParseResult(symbols=[], imports=[])
        src = content.encode("utf-8", errors="replace")
        tree = parser.parse(src)
        symbols: list[ParsedSymbol] = []
        imports: list[ParsedImport] = []

        def walk(node: Node) -> None:
            if node.type == "use_declaration":
                arg = node.child_by_field_name("argument")
                if arg is not None:
                    imports.append(ParsedImport(source=self._node_text(arg, src), kind="rust"))
            elif node.type in ("function_item", "struct_item", "enum_item", "trait_item"):
                name_node = node.child_by_field_name("name")
                if name_node is not None:
                    symbols.append(
                        ParsedSymbol(
                            name=self._node_text(name_node, src),
                            kind=node.type.replace("_item", ""),
                            file_path=str(path),
                            start_line=node.start_point[0] + 1,
                            end_line=node.end_point[0] + 1,
                        )
                    )
            for child in node.children:
                walk(child)

        walk(tree.root_node)
        return ParseResult(symbols=symbols, imports=imports)


_SHARED_REGISTRY = ParserRegistry()


def get_parser_registry() -> ParserRegistry:
    return _SHARED_REGISTRY
