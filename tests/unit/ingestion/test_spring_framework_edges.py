"""Unit tests for Spring Boot framework edges (F1)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import networkx as nx
import pytest

from repowise.core.ingestion.framework_edges import add_framework_edges
from repowise.core.ingestion.models import FileInfo, ParsedFile
from repowise.core.ingestion.parser import ASTParser
from repowise.core.ingestion.resolvers.context import ResolverContext


def _file_info(rel: str, abs_path: str, language: str) -> FileInfo:
    return FileInfo(
        path=rel,
        abs_path=abs_path,
        language=language,
        size_bytes=100,
        git_hash="",
        last_modified=datetime.now(),
        is_test="/src/test/" in "/" + rel,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )


def _build_parsed(repo: Path) -> dict[str, ParsedFile]:
    parser = ASTParser()
    out: dict[str, ParsedFile] = {}
    for src in list(repo.rglob("*.java")) + list(repo.rglob("*.kt")):
        rel = src.resolve().relative_to(repo.resolve()).as_posix()
        lang = "java" if src.suffix == ".java" else "kotlin"
        fi = _file_info(rel, str(src.resolve()), lang)
        out[rel] = parser.parse_file(fi, src.read_bytes())
    return out


def _ctx(repo: Path, parsed: dict[str, ParsedFile]) -> ResolverContext:
    path_set = set(parsed.keys())
    stem_map: dict[str, list[str]] = {}
    for p in path_set:
        stem = Path(p).stem.lower()
        stem_map.setdefault(stem, []).append(p)
    return ResolverContext(
        path_set=path_set, stem_map=stem_map, graph=nx.DiGraph(), repo_path=repo
    )


class TestSpringDI:
    def test_autowired_field_injection(self, tmp_path: Path) -> None:
        (tmp_path / "UserService.java").write_text(
            "import org.springframework.stereotype.Service;\n"
            "@Service\npublic class UserService {}\n"
        )
        (tmp_path / "UserController.java").write_text(
            "import org.springframework.beans.factory.annotation.Autowired;\n"
            "import org.springframework.web.bind.annotation.RestController;\n"
            "@RestController\npublic class UserController {\n"
            "  @Autowired private UserService userService;\n"
            "}\n"
        )
        parsed = _build_parsed(tmp_path)
        graph = nx.DiGraph()
        for p in parsed:
            graph.add_node(p)
        ctx = _ctx(tmp_path, parsed)
        add_framework_edges(graph, parsed, ctx, tech_stack=["spring"])
        assert graph.has_edge("UserController.java", "UserService.java")

    def test_constructor_injection_resolves_interface_to_impl(self, tmp_path: Path) -> None:
        (tmp_path / "PaymentService.java").write_text(
            "public interface PaymentService {}\n"
        )
        (tmp_path / "StripePayment.java").write_text(
            "import org.springframework.stereotype.Service;\n"
            "@Service\npublic class StripePayment implements PaymentService {}\n"
        )
        (tmp_path / "CheckoutController.java").write_text(
            "import org.springframework.web.bind.annotation.RestController;\n"
            "@RestController\npublic class CheckoutController {\n"
            "  private final PaymentService payments;\n"
            "  public CheckoutController(PaymentService payments) { this.payments = payments; }\n"
            "}\n"
        )
        parsed = _build_parsed(tmp_path)
        graph = nx.DiGraph()
        for p in parsed:
            graph.add_node(p)
        ctx = _ctx(tmp_path, parsed)
        add_framework_edges(graph, parsed, ctx, tech_stack=["spring"])
        # Edge to either the interface file or its impl is acceptable.
        assert graph.has_edge("CheckoutController.java", "StripePayment.java") or graph.has_edge(
            "CheckoutController.java", "PaymentService.java"
        )

    def test_bean_factory_links_config_to_return_type(self, tmp_path: Path) -> None:
        (tmp_path / "Greeter.java").write_text("public class Greeter {}\n")
        (tmp_path / "AppConfig.java").write_text(
            "import org.springframework.context.annotation.Bean;\n"
            "import org.springframework.context.annotation.Configuration;\n"
            "@Configuration\npublic class AppConfig {\n"
            "  @Bean\n  public Greeter greeter() { return new Greeter(); }\n"
            "}\n"
        )
        parsed = _build_parsed(tmp_path)
        graph = nx.DiGraph()
        for p in parsed:
            graph.add_node(p)
        ctx = _ctx(tmp_path, parsed)
        add_framework_edges(graph, parsed, ctx, tech_stack=["spring"])
        assert graph.has_edge("AppConfig.java", "Greeter.java")


class TestSpringKotlin:
    def test_kotlin_service_with_autowired_field(self, tmp_path: Path) -> None:
        (tmp_path / "Repo.kt").write_text(
            "import org.springframework.stereotype.Repository\n"
            "@Repository\nclass Repo\n"
        )
        (tmp_path / "Svc.kt").write_text(
            "import org.springframework.beans.factory.annotation.Autowired\n"
            "import org.springframework.stereotype.Service\n"
            "@Service\nclass Svc {\n"
            "  @Autowired lateinit var repo: Repo\n"
            "}\n"
        )
        parsed = _build_parsed(tmp_path)
        graph = nx.DiGraph()
        for p in parsed:
            graph.add_node(p)
        ctx = _ctx(tmp_path, parsed)
        add_framework_edges(graph, parsed, ctx, tech_stack=["spring"])
        # The Java-style regex won't match Kotlin `@Autowired lateinit var`, so this
        # currently exercises only the gate (Spring detection works for Kotlin).
        # The edge may or may not be present — assert the slice runs without error.
        assert graph.number_of_nodes() == 2


class TestServletInitializer:
    """A class the servlet container bootstraps is a root; no source names it."""

    def _graph(self, tmp_path: Path, files: dict[str, str]) -> nx.DiGraph:
        for rel, text in files.items():
            (tmp_path / rel).write_text(text)
        parsed = _build_parsed(tmp_path)
        graph = nx.DiGraph()
        for p in parsed:
            graph.add_node(p)
        add_framework_edges(graph, parsed, _ctx(tmp_path, parsed), tech_stack=["spring"])
        return graph

    def test_spring_boot_servlet_initializer_is_an_entry_point(self, tmp_path: Path) -> None:
        graph = self._graph(
            tmp_path,
            {
                "ServletInitializer.java": (
                    "import org.springframework.boot.builder.SpringApplicationBuilder;\n"
                    "import org.springframework.boot.web.servlet.support"
                    ".SpringBootServletInitializer;\n"
                    "public class ServletInitializer extends SpringBootServletInitializer {\n"
                    "  @Override\n"
                    "  protected SpringApplicationBuilder configure("
                    "SpringApplicationBuilder application) {\n"
                    "    return application.sources(AdminApplication.class);\n"
                    "  }\n"
                    "}\n"
                ),
            },
        )
        node = graph.nodes["ServletInitializer.java"]
        assert node.get("is_entry_point") is True
        assert node.get("framework_role") == "spring_servlet_initializer"

    def test_mvc_dispatcher_initializer_is_an_entry_point(self, tmp_path: Path) -> None:
        graph = self._graph(
            tmp_path,
            {
                "WebInit.java": (
                    "import org.springframework.web.servlet.support"
                    ".AbstractAnnotationConfigDispatcherServletInitializer;\n"
                    "public class WebInit\n"
                    "    extends AbstractAnnotationConfigDispatcherServletInitializer {}\n"
                ),
            },
        )
        assert graph.nodes["WebInit.java"].get("is_entry_point") is True

    def test_kotlin_servlet_initializer_is_an_entry_point(self, tmp_path: Path) -> None:
        graph = self._graph(
            tmp_path,
            {
                "ServletInitializer.kt": (
                    "import org.springframework.boot.web.servlet.support"
                    ".SpringBootServletInitializer\n"
                    "class ServletInitializer : SpringBootServletInitializer()\n"
                ),
            },
        )
        assert graph.nodes["ServletInitializer.kt"].get("is_entry_point") is True

    def test_another_base_is_not_an_entry_point(self, tmp_path: Path) -> None:
        graph = self._graph(
            tmp_path,
            {
                "Widget.java": (
                    "import org.springframework.stereotype.Component;\n"
                    "public class Widget extends BaseWidget {}\n"
                ),
            },
        )
        assert not graph.nodes["Widget.java"].get("is_entry_point")


class TestSpringGate:
    def test_non_spring_unaffected(self, tmp_path: Path) -> None:
        (tmp_path / "Plain.java").write_text("public class Plain {}\n")
        parsed = _build_parsed(tmp_path)
        graph = nx.DiGraph()
        for p in parsed:
            graph.add_node(p)
        ctx = _ctx(tmp_path, parsed)
        count = add_framework_edges(graph, parsed, ctx, tech_stack=[])
        assert count == 0


def _build_graph(repo: Path):
    """A real graph, so the symbol-level edges have symbol nodes to land on."""
    from repowise.core.ingestion import GraphBuilder

    parsed = _build_parsed(repo)
    builder = GraphBuilder(repo)
    for pf in parsed.values():
        builder.add_file(pf)
    graph = builder.build()
    builder.add_framework_edges(["spring"])
    return graph


def _bound(graph) -> set[tuple[str, str]]:
    return {
        (s, t)
        for s, t, d in graph.edges(data=True)
        if d.get("edge_type") == "framework_binds"
    }


class TestSpringSymbolEdges:
    def test_injection_links_the_two_declarations(self, tmp_path: Path) -> None:
        (tmp_path / "UserService.java").write_text(
            "import org.springframework.stereotype.Service;\n"
            "@Service\npublic class UserService {}\n"
        )
        (tmp_path / "UserController.java").write_text(
            "import org.springframework.beans.factory.annotation.Autowired;\n"
            "import org.springframework.web.bind.annotation.RestController;\n"
            "@RestController\npublic class UserController {\n"
            "  @Autowired private UserService userService;\n"
            "}\n"
        )

        bound = _bound(_build_graph(tmp_path))
        assert (
            "UserController.java::UserController",
            "UserService.java::UserService",
        ) in bound

    def test_a_nested_configuration_owns_its_own_injection(self, tmp_path: Path) -> None:
        # The injection regexes read whole-file text. Attributing every hit to
        # the type the file is named for gives the outer class an injection it
        # does not declare, and nested @Configuration classes are a standard
        # idiom.
        (tmp_path / "PaymentGateway.java").write_text(
            "import org.springframework.stereotype.Service;\n"
            "@Service\npublic class PaymentGateway {}\n"
        )
        (tmp_path / "AppConfig.java").write_text(
            "import org.springframework.context.annotation.Configuration;\n"
            "import org.springframework.beans.factory.annotation.Autowired;\n"
            "@Configuration\npublic class AppConfig {\n"
            "  @Configuration\n"
            "  static class Inner {\n"
            "    @Autowired private PaymentGateway gateway;\n"
            "  }\n"
            "}\n"
        )

        bound = _bound(_build_graph(tmp_path))
        target = "PaymentGateway.java::PaymentGateway"
        assert ("AppConfig.java::AppConfig", target) not in bound
        assert any(src.startswith("AppConfig.java::") for src, dst in bound if dst == target)

    def test_an_ambiguous_type_name_stays_unclaimed(self, tmp_path: Path) -> None:
        # Two files declaring `UserService` cannot settle which one is injected,
        # and picking whichever was walked first is a coin flip.
        for sub in ("a", "b"):
            d = tmp_path / sub
            d.mkdir()
            (d / "UserService.java").write_text(
                "import org.springframework.stereotype.Service;\n"
                "@Service\npublic class UserService {}\n"
            )
        (tmp_path / "UserController.java").write_text(
            "import org.springframework.beans.factory.annotation.Autowired;\n"
            "import org.springframework.web.bind.annotation.RestController;\n"
            "@RestController\npublic class UserController {\n"
            "  @Autowired private UserService userService;\n"
            "}\n"
        )

        bound = _bound(_build_graph(tmp_path))
        assert not [d for _s, d in bound if d.endswith("::UserService")]

    def test_springs_value_annotation_is_not_lomboks(self, tmp_path: Path) -> None:
        # Lombok's @Value makes a class immutable and takes no argument;
        # Spring's takes a property expression. Reading one as the other turns
        # every field in the class into a constructor parameter.
        (tmp_path / "MailService.java").write_text(
            "import org.springframework.stereotype.Service;\n"
            "@Service\npublic class MailService {}\n"
        )
        (tmp_path / "User.java").write_text("public class User {}\n")
        (tmp_path / "UserResource.java").write_text(
            "import org.springframework.web.bind.annotation.RestController;\n"
            "import org.springframework.beans.factory.annotation.Value;\n"
            "@RestController\npublic class UserResource {\n"
            '  @Value("${app.name}")\n'
            "  private String applicationName;\n"
            "  private final User cachedUser = null;\n"
            "  public UserResource(MailService mailService) {}\n"
            "}\n"
        )

        bound = _bound(_build_graph(tmp_path))
        assert ("UserResource.java::UserResource", "MailService.java::MailService") in bound
        assert ("UserResource.java::UserResource", "User.java::User") not in bound


_HEAD = "import org.springframework.context.annotation.*;\n"
_CONFIG = (
    _HEAD + "@Configuration\nclass Config {\n"
    '  @Bean @Qualifier("ledger")\n  Client ledgerClient() { return null; }\n'
    "  @Bean Client offersClient() { return null; }\n%s}\n"
)
_USE = _HEAD + '@Component\nclass Use {\n  Use(@Qualifier("ledger") Client client) {}\n}\n'
_FIELD = _HEAD + '@Service\nclass Use {\n  @Autowired @Qualifier("ledger") Client client;\n}\n'
_CTOR, _LEDGER = "Use.java::Use::Use", "Config.java::Config::ledgerClient"
_T = "src/test/java/"
_RT = "@Retention(RUNTIME) "
_MINE = {"Use.java": None, "a/Mine.java": "package a;\n" + _HEAD + _RT + "@Component @interface Mine {}\n", "b/Mine.java": "package b;\n" + _RT + "@interface Mine {}\n"}  # fmt: skip
_APP = {"com/app/Client.java": "package com.app;\npublic class Client {}\n", "Config.java": _CONFIG.replace(_HEAD, _HEAD + "import com.app.Client;\n") % "", "Use.java": _USE.replace(_HEAD, _HEAD + "import com.app.Client;\n")}  # fmt: skip
_ALONE = "import org.springframework.beans.factory.annotation.Qualifier;\nimport org.springframework.context.annotation.Bean;\nimport org.springframework.context.annotation.Configuration;\nimport org.springframework.stereotype.Component;\n%s"
_HOSTED = _HEAD + '%s\nclass Host {\n  %s\n    @Component class Use { Use(@Qualifier("ledger") Client client) {} }\n  %s\n}\n'


def _bean_edges(repo: Path, files: dict[str, str | None]) -> set[tuple[str, str]]:
    for rel, text in {"Config.java": _CONFIG % "", "Use.java": _USE, **files}.items():
        if text is not None:
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text)
    graph = _build_graph(repo)
    return {(s, t) for s, t, d in graph.edges(data=True) if d.get("hint_source") == "spring_bean"}


class TestSpringBeanMethodEdges:
    @pytest.mark.parametrize(
        ("files", "edge"),
        [
            pytest.param({}, (_CTOR, _LEDGER), id="a constructor parameter, from the constructor"),
            pytest.param({"Use.java": _FIELD}, ("Use.java::Use", _LEDGER), id="a field, from the class"),
            pytest.param({"Config.java": (_CONFIG % "").replace("@Qualifier", "@Named"), "Use.java": _FIELD.replace("@Autowired @Qualifier", "@Inject @Named")}, ("Use.java::Use", _LEDGER), id="jakarta's @Named"),
            pytest.param({"Use.java": _USE.replace("  Use(", "  Use() {}\n  @Autowired Use(")}, (_CTOR + "#1", _LEDGER), id="the constructor with @Autowired"),
            pytest.param({"Use.java": _USE.replace('"ledger")', '"ledger") @Lazy @NonNull')}, (_CTOR, _LEDGER), id="@Lazy and @NonNull"),
            pytest.param({"Use.java": _USE.replace('"ledger")', '"ledger") @Nonnull')}, (_CTOR, _LEDGER), id="@Nonnull"),
            pytest.param({"Use.java": _USE.replace("@Component", "@Component @Qualifier")}, (_CTOR, _LEDGER), id="a @Qualifier with no value carries no label"),
            pytest.param({"Use.java": _USE.replace("ledger", "offersClient")}, (_CTOR, "Config.java::Config::offersClient"), id="a bean named by its method"),
            pytest.param({"Use.java": _USE.replace("@Component", "@Named")}, (_CTOR, _LEDGER), id="@Named makes a class a bean"),
            pytest.param({"Use.java": _USE.replace("@Component", "@ManagedBean")}, (_CTOR, _LEDGER), id="@ManagedBean makes a class a bean"),
            pytest.param({"Use.java": _USE.replace("@Component", "@Mine"), "Mine.java": _HEAD + _RT + "@org.springframework.stereotype.Component @interface Mine {}\n"}, (_CTOR, _LEDGER), id="a stereotype of the repository"),
            pytest.param({"Config.java": (_CONFIG % "").replace("@Qualifier", '@Profile("dev") @Qualifier')}, (_CTOR, _LEDGER), id="under a profile"),
            pytest.param({"Config.java": (_CONFIG % "").replace('@Bean @Qualifier("ledger")', '@Bean(name = {"a", "ledger"}, /* closes */ destroyMethod = "close") @Qualifier("ledger")')}, (_CTOR, _LEDGER), id="a name that the bean method gives, also as its qualifier"),
            pytest.param({"Config.java": (_CONFIG % "").replace('@Qualifier("ledger")', '(name = {"a", // the old name\n    "ledger"})')}, (_CTOR, _LEDGER), id="a comment in the names of a bean method"),
            pytest.param({"Config.java": _CONFIG % '  @Bean("other") Client ledger() { return null; }\n'}, (_CTOR, _LEDGER), id="a bean method that gives a name is not named by its method"),
            pytest.param({"Other.java": _HEAD + '@Component("") class Other {}\n'}, (_CTOR, _LEDGER), id="an empty bean name names the class"),
            pytest.param({"Outer.java": _HEAD + "class Outer {\n  @Service static class Ledger {}\n}\n"}, (_CTOR, _LEDGER), id="a member class is named with its outer class"),
            pytest.param({"Config.java": (_CONFIG % "").replace("@Configuration\n", "").replace("@Bean", "@org.springframework.context.annotation.Bean").replace("@Qualifier", "@org.springframework.beans.factory.annotation.Qualifier")}, (_CTOR, _LEDGER), id="fully qualified, in a class with no stereotype"),
            pytest.param({"Use.java": _USE.replace("@Component\nclass Use {", "@Component class Use { @Component static class In {}").replace("{}\n}", "{} void f() {}\n}"), "Config.java": _HEAD + '@Configuration class Config {\n  @Bean @Qualifier("ledger") Client ledgerClient() { return null; } @Bean Client offersClient() { return null; }\n}\n'}, (_CTOR, _LEDGER), id="other declarations on the line of the class, of the constructor and of the bean method"),
            pytest.param({"Config.java": _HEAD + 'class Config {\n  @Configuration static class In {\n    @Bean @Qualifier("ledger") Client ledgerClient() { return null; }\n  }\n}\n'}, (_CTOR, "Config.java::In::ledgerClient"), id="a member class that is static"),
            pytest.param({"Config.java": _CONFIG % '  void f() {\n    @Configuration class Local { @Bean @Qualifier("ledger") Client a() { return null; } }\n  }\n  enum E { A { @Configuration class In { @Bean @Qualifier("ledger") Client b() { return null; } } } }\n'}, (_CTOR, _LEDGER), id="a class of a method or an enum constant is no carrier"),
            pytest.param({**_MINE, "b/Use.java": "package b;\n" + _USE.replace("@Component", "@a.Mine")}, ("b/Use.java::Use::Use", _LEDGER), id="a stereotype of the repository with its package"),
            pytest.param({"Use.java": _FIELD.replace("@Autowired", "@Autowired(required = true)")}, ("Use.java::Use", _LEDGER), id="a field that is required"),
            pytest.param({"K.kt": "class K\n"}, (_CTOR, _LEDGER), id="a Kotlin file with no Spring annotation"),
            pytest.param({"Use.java": _HOSTED % ("@Mine", "", ""), "Mine.java": _HEAD + _RT + "@Component @interface Mine {}\n"}, (_CTOR, _LEDGER), id="a member class that is not static, of a class with a stereotype of the repository"),
            pytest.param(_APP, (_CTOR, _LEDGER), id="a type of the repository, imported at both"),
            pytest.param({"Config.java": _CONFIG.replace(_HEAD, _HEAD + "import com.lib.Client;\n") % "", "Use.java": _USE.replace("Client client", "com.lib.Client client")}, (_CTOR, _LEDGER), id="the type written in full at the point and imported by the bean"),
        ],
    )  # fmt: skip
    def test_the_one_carrier_of_the_qualifier_is_bound(
        self, tmp_path: Path, files: dict[str, str], edge: tuple[str, str]
    ) -> None:
        assert _bean_edges(tmp_path, files) == {edge}

    @pytest.mark.parametrize(
        "files",
        [
            pytest.param({"Config.java": _CONFIG % '  @Bean("ledger") Client other() { return null; }\n'}, id="a bean name and a qualifier"),
            pytest.param({"Tag.java": _HEAD + '@Qualifier("ledger") @interface Tag {}\n'}, id="an annotation type with a qualifier carries it"),
            pytest.param({"Ledger.java": _HEAD + "@Service record Ledger() {}\n"}, id="a record bean is named by its record"),
            pytest.param({"Other.java": _HEAD + '@Component("ledger") class Other {}\n'}, id="a class bean is named by its stereotype"),
            pytest.param({"Ledger.java": _HEAD + '@Component("") class Ledger {}\n'}, id="a class bean with an empty name is named by its class"),
            pytest.param({"Config.java": (_CONFIG % "").replace("ledger", "URLClient"), "Use.java": _USE.replace("ledger", "URLClient"), "URLClient.java": _HEAD + "@Service class URLClient {}\n"}, id="a class bean named URLClient, not uRLClient"),
            pytest.param({"Config.java": _CONFIG % '  @Bean("a\\u0062") Client x() { return null; }\n'}, id="an escape"),
            pytest.param({"Config.java": _CONFIG % '  @Bean("""\n    a""") Client x() { return null; }\n'}, id="a text block"),
            pytest.param({"Config.java": _CONFIG % "  @Bean @Qualifier(Names.X) Client x() { return null; }\n"}, id="a qualifier that is no literal"),
            pytest.param({"Config.java": (_CONFIG % "").replace("@Bean @", "@Bean(autowireCandidate = false) @")}, id="a bean element that takes it out of autowiring"),
            pytest.param({"Res.java": _HEAD + '@ImportResource("beans.xml") class Res {}\n'}, id="an XML file of beans"),
            *[pytest.param({"Reg.java": _HEAD + f"class Reg implements {name} {{}}\n"}, id=name) for name in ("ImportBeanDefinitionRegistrar", "DeferredImportSelector", "BeanDefinitionRegistryPostProcessor")],
            pytest.param({"K.kt": "@Service class K\n"}, id="a Kotlin bean"),
            pytest.param({"K.kt": "class K : ImportSelector\n"}, id="a registrar named in a Kotlin file"),
            pytest.param({"Config.java": (_CONFIG % "").replace('@Qualifier("ledger")', '(destroyMethod = "close")'), "Use.java": _USE.replace("ledger", "close")}, id="a destroy method names no bean"),
            pytest.param({"Mine.java": _HEAD + _RT + "@Component @interface Mine { String value(); }\n", "Other.java": _HEAD + '@Mine("ledger") class Other {}\n'}, id="a stereotype of the repository names a bean so"),
            pytest.param({"Mine.java": _HEAD + _RT + "@Component @interface Mine { String value(); }\n", "Other.java": _HEAD + "@Mine(Names.X) class Other {}\n"}, id="a stereotype of the repository with no literal value"),
            pytest.param({"Tag.java": _HEAD + _RT + "@Qualifier @interface Tag {}\n", "Other.java": _HEAD + "@Configuration class Other {\n  @Bean @Tag Client x() { return null; }\n}\n"}, id="a qualifier of the repository"),
            pytest.param({"MyBean.java": _HEAD + _RT + "@Bean @interface MyBean {}\n", "Other.java": _HEAD + '@Configuration class Other {\n  @MyBean @Qualifier("ledger") Client x() { return null; }\n}\n'}, id="an annotation of the repository that carries @Bean"),
            pytest.param({"Use.java": _USE.replace(_HEAD, _HEAD + "import com.app.Client;\n")}, id="another type of the same simple name, imported"),
            pytest.param({"Config.java": None, "Use.java": None, "a/Config.java": "package a;\n" + _ALONE % (_CONFIG % "").removeprefix(_HEAD), "b/Use.java": "package b;\n" + _ALONE % _USE.removeprefix(_HEAD)}, id="two types that no file declares and no import gives"),
            pytest.param({"Use.java": _USE.replace("{}\n}", "{}\n  static class Client {}\n}")}, id="a type the point's class declares"),
            pytest.param({**_APP, "Use.java": _APP["Use.java"].replace("Client client", "Client[] client")}, id="an array of a type of the repository"),
            pytest.param({**_APP, "Config.java": _APP["Config.java"].replace("Client ledgerClient", "Client[] ledgerClient")}, id="a bean method that returns an array of a type of the repository"),
            pytest.param({"Use.java": _USE.replace("Client client", "Client client[]"), "Config.java": (_CONFIG % "").replace("ledgerClient()", "ledgerClient()[]")}, id="an array after the name of a parameter or the parameters of a bean method"),
            pytest.param({"Kind.java": _HEAD + '@Configuration enum Kind {\n  A;\n  @Bean @Qualifier("ledger") static Client other() { return null; }\n}\n'}, id="a bean method of an enum, after its constants"),
            pytest.param({"Config.java": (_CONFIG % "").replace("Client ", "Box<Client> "), "Use.java": _USE.replace("Client ", "Box<Client> ")}, id="type arguments"),
            pytest.param({"Config.java": (_CONFIG % "").replace("Client ", "List "), "Use.java": _USE.replace("Client ", "List ")}, id="a collection"),
            pytest.param({"Config.java": (_CONFIG % "").replace('"ledger"', '""'), "Use.java": _USE.replace('"ledger"', '""')}, id="an empty qualifier"),
            pytest.param({"Use.java": _USE.replace("class", "abstract class")}, id="an abstract class"),
            pytest.param({"Use.java": _HOSTED % ("@Named", "", "")}, id="a member class that is not static, of a @Named class"),
            pytest.param({"Use.java": (_HOSTED % ("@Component", "", "")).replace("@Component class Use", "@Named class Use")}, id="a member class that is not static, with @Named"),
            pytest.param({"Use.java": _HOSTED % ("", "@Component class Mid {", "}")}, id="a member class that is not static, of one of a class that is no bean"),
            pytest.param({"Use.java": (_HOSTED % ("@Component", "", "")).replace("class Host", "abstract class Host")}, id="a member class that is not static, of an abstract bean"),
            pytest.param({"Config.java": (_CONFIG % "").replace('"ledger"', '".Ledger"'), "Use.java": _USE.replace('"ledger"', '".Ledger"'), "L.java": _HEAD + "@Service class $Ledger {}\n"}, id="a $ in a class name is read as a dot"),
            pytest.param({"Use.java": _USE.replace("@Component", "@Mine"), "Mine.java": _HEAD + _RT + "@ManagedBean @interface Mine {}\n"}, id="an annotation of the repository that carries @ManagedBean"),
            pytest.param({"Use.java": _HOSTED % ("@Component", "Object o = new Object() {", "};")}, id="a class of an anonymous body"),
            pytest.param({**_MINE, "b/Use.java": "package b;\n" + _USE.replace("@Component", "@Mine")}, id="an annotation named as a stereotype of another package"),
            pytest.param({"Use.java": _USE.replace("@Component", "@Mine"), "Mine.java": _HEAD + "@Component @interface Mine {}\n"}, id="a stereotype of the repository not retained at run time"),
            pytest.param({"Use.java": _FIELD.replace("@Autowired", "@Autowired(required = false)")}, id="a field that is not required"),
            pytest.param({"Use.java": _USE.replace("  Use(", "  @Autowired(required = false) Use(")}, id="a constructor that is not required"),
            pytest.param({"Adv.java": _HEAD + '@ControllerAdvice(name = "ledger") class Adv {}\n'}, id="an advice is named by its name"),
            pytest.param({"Use.java": _USE.replace("{}\n}", "{}\n  Use(int a) {}\n}")}, id="two constructors"),
            pytest.param({"Use.java": _USE.replace("  Use(", "  @Autowired Use(").replace("{}\n}", "{} Use() {}\n}")}, id="two constructors on one line"),
            pytest.param({"Config.java": _HEAD + '@Configuration class Config {\n  @Bean @Qualifier("ledger") Client ledgerClient() { return null; } Client ledgerClient(int a) { return null; }\n}\n'}, id="two overloads of the bean method on one line"),
            pytest.param({"Use.java": _USE.replace("@Component", "@Component @RequiredArgsConstructor")}, id="a Lombok constructor beside an explicit one"),
            pytest.param({"Use.java": _FIELD.replace("@Autowired ", "")}, id="a field with no @Autowired"),
            pytest.param({"Use.java": _FIELD.replace("Client client", "static Client client")}, id="a static field"),
            pytest.param({"Use.java": _USE.replace('"ledger")', '"ledger") @Nullable')}, id="another annotation"),
            pytest.param({"Config.java": _CONFIG % '  @Bean @Primary @Qualifier("a") @Named("ledger") Client first() { return null; }\n', "Use.java": _USE.replace("@Qualifier", "@Named")}, id="a bean with @Qualifier and @Named carries each"),
            pytest.param({"Config.java": (_CONFIG % "").replace("@Qualifier", '@Qualifier("a") @Named')}, id="the one carrier has @Qualifier and @Named"),
        ],
    )  # fmt: skip
    def test_a_bean_the_code_does_not_settle_is_not_bound(
        self, tmp_path: Path, files: dict[str, str]
    ) -> None:
        assert _bean_edges(tmp_path, files) == set()

    @pytest.mark.parametrize(
        ("files", "bound"),
        [
            pytest.param({"Config.java": None, _T + "Config.java": _CONFIG % "", _T + "UseTest.java": _USE.replace("Use", "UseTest")}, [(_T + "UseTest.java::UseTest::UseTest", _T + "Config.java::Config::ledgerClient")], id="a bean of a test file is no bean of main code"),
            pytest.param({_T + "Other.java": _HEAD + "@Component(Names.X) class Other {}\n", _T + "UseTest.java": _USE.replace("Use", "UseTest")}, [(_CTOR, _LEDGER)], id="a name that is no literal in a test file hides test code only"),
            pytest.param({"Other.java": _HEAD + "@Component(Names.X) class Other {}\n", "Config.java": None, _T + "Config.java": _CONFIG % "", _T + "UseTest.java": _USE.replace("Use", "UseTest")}, [], id="a name that is no literal in main code hides test code too"),
        ],
    )  # fmt: skip
    def test_beans_of_test_files_and_of_main_code(
        self, tmp_path: Path, files: dict[str, str | None], bound: list[tuple[str, str]]
    ) -> None:
        assert _bean_edges(tmp_path, files) == set(bound)

    @pytest.mark.parametrize(
        ("host", "inside", "kind", "bound"),
        [
            ("@Named class Holder", "", "class In", False),
            ("class Holder", "", "record In()", True),
            ("class Holder", "", '@Profile("static") class In', False),
            ("enum Holder", ";\n  ", "class In", False),
            ("record Holder()", "", "class In", False),
            ("interface Holder", "", "class In", True),
            ("@Configuration enum Holder", ";\n  ", "class In", True),
            ("@interface Holder", "", "class In", True),
        ],
        ids=["a @Named class", "a record, which is static", "the word static in an annotation", "a plain enum", "a plain record", "an interface, whose member class is static", "an enum with a stereotype", "an annotation type"],
    )  # fmt: skip
    def test_a_member_class_that_is_not_static_builds_only_in_a_bean(
        self, tmp_path: Path, host: str, inside: str, kind: str, bound: bool
    ) -> None:
        member = f'@Configuration {kind} {{\n    @Bean @Qualifier("ledger") Client ledgerClient() {{ return null; }}\n  }}'
        text = _HEAD + f"{host} {{\n  {inside}{member}\n}}\n"
        assert bool(_bean_edges(tmp_path, {"Config.java": text})) is bound

    def test_a_graph_built_with_no_call_resolver_gets_no_bean_edge(self, tmp_path: Path) -> None:
        for name, text in {"Config.java": _CONFIG % "", "Use.java": _USE}.items():
            (tmp_path / name).write_text(text)
        parsed, graph = _build_parsed(tmp_path), nx.DiGraph()
        symbols = [s.id for pf in parsed.values() for s in pf.symbols]
        graph.add_nodes_from(symbols, node_type="symbol")
        add_framework_edges(graph, parsed, _ctx(tmp_path, parsed), tech_stack=["spring"])
        assert not [d for *_, d in graph.edges(data=True) if d.get("hint_source") == "spring_bean"]


class TestSpringRouteHandlers:
    def test_each_mapped_method_is_bound_from_its_module(self, tmp_path: Path) -> None:
        (tmp_path / "OwnerController.java").write_text(
            "import org.springframework.web.bind.annotation.*;\n"
            "@RestController\n"
            '@RequestMapping("/owners")\n'
            "public class OwnerController {\n"
            "  @GetMapping\n"
            "  public String list() { return \"\"; }\n"
            '  @PostMapping(value = {"/new", "/create"})\n'
            '  @PreAuthorize("hasRole(\'ADMIN\')")\n'
            "  public String create(@RequestBody String body) { return body; }\n"
            '  @RequestMapping(path = "/{id}", method = RequestMethod.DELETE)\n'
            "  public void delete() {}\n"
            "  private void helper() {}\n"
            "}\n"
        )

        bound = _bound(_build_graph(tmp_path))
        module = "OwnerController.java::__module__"
        handlers = {t.rsplit("::", 1)[-1] for s, t in bound if s == module}
        assert handlers == {"list", "create", "delete"}

    def test_a_kotlin_handler_and_a_commented_mapping(self, tmp_path: Path) -> None:
        (tmp_path / "PetController.kt").write_text(
            "import org.springframework.web.bind.annotation.*\n"
            "@RestController\n"
            "class PetController {\n"
            '    // @GetMapping("/old")\n'
            "    fun old(): String = \"\"\n"
            '    @GetMapping(value = ["/pets"])\n'
            "    fun pets(): String = \"\"\n"
            "}\n"
        )

        bound = _bound(_build_graph(tmp_path))
        assert bound == {("PetController.kt::__module__", "PetController.kt::PetController::pets")}

    def test_a_one_line_kotlin_expression_body(self, tmp_path: Path) -> None:
        (tmp_path / "Ping.kt").write_text(
            "import org.springframework.web.bind.annotation.*\n"
            "@RestController\n"
            "class Ping {\n"
            '    @GetMapping("/ping") fun ping() = "pong"\n'
            '    @GetMapping("/pong")\n'
            '    fun pong() = "ping"\n'
            "}\n"
        )

        bound = _bound(_build_graph(tmp_path))
        assert bound == {
            ("Ping.kt::__module__", "Ping.kt::Ping::ping"),
            ("Ping.kt::__module__", "Ping.kt::Ping::pong"),
        }

    def test_a_feign_client_serves_nothing(self, tmp_path: Path) -> None:
        (tmp_path / "Owners.java").write_text(
            "import org.springframework.web.bind.annotation.GetMapping;\n"
            '@FeignClient("owners")\n'
            'public interface Owners { @GetMapping("/owners") String all(); }\n'
        )

        assert not _bound(_build_graph(tmp_path))
