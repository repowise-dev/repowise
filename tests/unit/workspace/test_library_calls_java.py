"""Java's RestTemplate calls: which URL each one requests, read off the stored graph.

A ``// -> VERB /path`` on the line where a call ends is what it has to resolve
to, ``// -> ?`` a call without a path.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from repowise.core.pipeline.full_index import index_repo_full
from repowise.core.workspace.extractors.library_calls import resolve_library_calls
from repowise.core.workspace.extractors.library_calls.java_reader import read_java
from repowise.core.workspace.repo_index import open_repo_index

_ROOT = "src/main/java/shop/"
FILES = {
    _ROOT + "Paths.java": """
package shop;

public class Paths {
    public static final String ORDERS = "/orders";
}
""",
    _ROOT + "StockClient.java": """
package shop;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpEntity;
import org.springframework.http.HttpMethod;
import org.springframework.web.client.RestTemplate;
import org.springframework.web.util.UriComponentsBuilder;

import static shop.Paths.ORDERS;

public class StockClient {
    @Value("${stock.url:http://stock:8080/api}")
    private String stockUrl;
    @Value("${billing.url}")
    private String billingUrl;
    private final String host = "http://users";
    private final RestTemplate restTemplate;

    public StockClient(RestTemplate restTemplate) {
        this.restTemplate = restTemplate;
    }

    public String byField(long id) {
        return restTemplate.getForObject(stockUrl + "/items/" + id, String.class); // -> GET /api/items/{param}
    }

    public String byLocal(String id) {
        String url = String.format("%s/users/%s/cards", host, id);
        return restTemplate.exchange(url, HttpMethod.PUT, null, String.class).getBody(); // -> PUT /users/{param}/cards
    }

    public void byConstant(Object order) {
        restTemplate.postForEntity(host + ORDERS, order, String.class); // -> POST /orders
        restTemplate.postForEntity(host + Paths.ORDERS + "/all", order, String.class); // -> POST /orders/all
    }

    public void byBuilder(String q) {
        String url = UriComponentsBuilder.fromHttpUrl(billingUrl)
            .path("/bills")
            .queryParam("q", q)
            .toUriString();
        restTemplate.delete(url); // -> DELETE /bills
    }

    private String send(String path, HttpMethod method) {
        return restTemplate.exchange(host + path, method, null, String.class).getBody();
    }

    public void byHelper() {
        send("/helped", HttpMethod.GET); // -> GET /helped
        send("/helped/1", HttpMethod.POST); // -> POST /helped/1
    }

    private void load(String path) {
        restTemplate.getForObject(host + path, String.class);
    }

    private void load(String path, int page) {
        restTemplate.headForHeaders(host + path + "/pages");
    }

    public void byOverload() {
        load("/one"); // -> GET /one
        load("/two", 2); // -> HEAD /two/pages
    }

    public void unknown(String url, java.util.List<String> all) {
        restTemplate.getForObject(url, String.class); // -> ?
        all.forEach(host -> restTemplate.getForObject(host + "/each", String.class)); // -> GET /each
    }
}
""",
    _ROOT + "Regional.java": """
package shop;

import org.springframework.web.client.RestTemplate;

public class Regional {
    protected RestTemplate rest = new RestTemplate();

    protected String base() {
        return "http://regions/v1";
    }

    public void ask() {
        rest.getForObject(base() + "/regions", String.class); // -> ?
    }
}
""",
    _ROOT + "Northern.java": """
package shop;

import org.springframework.web.client.RestTemplate;

public class Northern extends Regional {
    private RestTemplate mine = new RestTemplate();

    @Override
    protected String base() {
        return "http://regions/v2";
    }

    public void check() {
        mine.getForObject(base() + "/checks", String.class); // -> GET /v2/checks
    }
}
""",
    "common/src/main/java/shop/common/Kinds.java": """
package shop.common;

public class Kinds {
    public static final String CARD = "card";
}
""",
    _ROOT + "Notifier.java": """
package shop;

import org.springframework.web.client.RestTemplate;
import shop.common.Kinds;

public class Notifier {
    private String url = "http://hooks/v3/alerts";
    private String hook;
    private RestTemplate restTemplate = new RestTemplate();

    public void setUrl(String url) {
        this.url = url;
    }

    public void send(String path, String id) {
        restTemplate.postForObject(url + "/" + id, null, String.class); // -> POST /v3/alerts/{param}
        restTemplate.postForObject(hook + "&at=" + id, null, String.class); // -> ?
        restTemplate.delete("http://kinds/" + Kinds.CARD + "/all"); // -> DELETE /card/all
    }

    private String signed(String path) {
        StringBuilder text = new StringBuilder("http://signed");
        text.append(path).append("?").append("key=");
        text.append("1");
        return text.toString();
    }

    public void build() {
        restTemplate.exchange(signed("/built"), org.springframework.http.HttpMethod.PATCH, null, String.class); // -> PATCH /built
        String url = new StringBuffer(64).append("http://sized").append("/sized").toString();
        restTemplate.getForObject(url, String.class); // -> GET /sized
    }
}
""",
    _ROOT + "Base.java": """
package shop;

import org.springframework.web.client.RestTemplate;

public class Base {
    protected static final String AREA = "/area";
    protected RestTemplate rest = new RestTemplate();
    protected String root;

    public Base(String root) {
        this.root = root;
    }
}
""",
    _ROOT + "Shapes.java": """
package shop;

import org.springframework.web.client.RestTemplate;
import org.springframework.web.util.UriComponentsBuilder;

public class Shapes extends Base {
    enum Page { HELP("/help"); final String at; Page(String at) { this.at = at; } String at() { return at; } }

    private static final long SHELF = 1_0L;
    private RestTemplate rest = new RestTemplate();
    private java.util.Map<String, String> cache = new java.util.HashMap<>();
    private String url = "http://field/field";
    private String kept = "/chosen";

    public Shapes() {
        super("http://base/v4");
    }

    public void setKept(String kept) {
        this.kept = kept;
    }

    public void ofTheClassAbove() {
        rest.delete(root + AREA + "/own"); // -> DELETE /v4/area/own
    }

    public void ofTheSamePackage() {
        rest.delete("http://same" + Paths.ORDERS + "/x"); // -> DELETE /orders/x
        rest.delete("http://enum" + Page.HELP.at() + "/x"); // -> DELETE /help/x
        rest.delete("http://set" + kept + "/x"); // -> DELETE /chosen/x
    }

    public void scopes(boolean local, java.util.List<String> all) {
        if (local) {
            String url = "http://local/local";
            rest.delete(url); // -> DELETE /local
        }
        rest.delete(url); // -> DELETE /field
        Runnable run = new Runnable() {
            public void run() {
                String all = "http://anonymous/anonymous";
                rest.delete(all); // -> DELETE /anonymous
            }
        };
    }

    public void builder(String id) {
        UriComponentsBuilder b = UriComponentsBuilder.fromHttpUrl(url).port(80);
        b.path("/held");
        b.pathSegment("of", id).queryParam("q", id);
        rest.delete(b.toUriString()); // -> DELETE /field/held/of/{param}
        rest.delete(UriComponentsBuilder.fromPath("/a").host("h").path("/b").toUriString()); // -> ?
    }

    public void changedElsewhere(java.util.List<String> ids) {
        StringBuilder inserted = new StringBuilder("http://h.io/inserted");
        inserted.insert(0, "x");
        rest.delete(inserted.toString()); // -> ?
        StringBuilder logged = new StringBuilder("http://h.io/logged");
        System.out.println(logged.append("/more"));
        rest.delete(logged.toString()); // -> ?
        StringBuilder handed = new StringBuilder("http://h.io/handed");
        extend(handed);
        rest.delete(handed.toString()); // -> ?
        StringBuilder repeated = new StringBuilder("http://h.io/repeated");
        for (String id : ids) {
            repeated.append("/").append(id);
        }
        rest.delete(repeated.toString()); // -> ?
        StringBuilder twice = new StringBuilder("http://h.io"); twice.append("/a"); twice.append("/b");
        rest.delete(twice.toString()); // -> ?
        String either;
        if (ids.isEmpty()) either = "http://h.io/a"; else either = "http://h.io/b";
        rest.delete(either); // -> ?
    }

    private void extend(StringBuilder text) {
        text.append("/more");
    }

    public void numbers(int page) {
        rest.delete("http://n/shelf/" + SHELF + "/" + (page + 1) + "/all"); // -> DELETE /shelf/10/{param}/all
        int tries = 0;
        tries++;
        rest.delete("http://n/try/" + tries); // -> DELETE /try/{param}
        rest.delete(String.format("http://n/%2$s/%1$s", "b", "a")); // -> DELETE /a/b
    }

    public void onOneLine(String id) {
        cache.put("http://not/sent", id); rest.put("http://sent/sent", id);
        cache.put("http://not/sent", with(() -> {
            rest.put("http://inner/inner", id); // -> PUT /inner
        }));
    }

    private String with(Runnable run) {
        return "";
    }

    public void ofAnother(Regional region) {
        rest.delete(region.base() + "/of-a-region"); // -> ?
    }
}
""",
    _ROOT + "NotAClient.java": """
package shop;

public class NotAClient {
    public String getForObject(String url, Class<?> type) {
        return url;
    }

    public void go() {
        getForObject("http://nothing/sent", String.class);
    }
}
""",
}
_POM = """<project><modelVersion>4.0.0</modelVersion><groupId>shop</groupId>
<artifactId>shop</artifactId><version>1</version><dependencies><dependency>
<groupId>org.springframework</groupId><artifactId>spring-web</artifactId>
<version>6.1.0</version></dependency></dependencies></project>
"""


def _expected() -> dict[tuple[str, int], set[str]]:
    return {
        (path, number): {f"http::{found[1]}::{found[2]}"} if found[1] else set()
        for path, source in FILES.items()
        for number, line in enumerate(source.split("\n"), 1)
        if (found := re.search(r"// -> (?:(\S+) (\S+)|\?)$", line))
    }


@pytest.fixture
async def repo(tmp_path: Path) -> Path:
    for path, source in {**FILES, "pom.xml": _POM}.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(source, encoding="utf-8")
    await index_repo_full(tmp_path)
    return tmp_path


async def test_each_call_resolves_to_what_its_comment_says(repo: Path) -> None:
    index = await open_repo_index("repo", repo)
    assert index is not None
    try:
        resolved = await resolve_library_calls("repo", index, FILES)
    finally:
        await index.close()
    found: dict[tuple[str, int], set[str]] = {}
    for call in resolved:
        ids = found.setdefault((call.file_path, call.lines[1]), set())
        if call.contract is not None:
            ids.add(call.contract.contract_id)
            assert call.contract.meta["client"] == "resttemplate"
    assert found == _expected()


def test_a_file_that_is_not_whole_is_read_as_far_as_it_goes() -> None:
    module = read_java("A.java", "class A { void f( { x.get(; } int g() { return 1; } }")
    assert module is not None


def test_a_long_chain_is_read_once_for_each_link() -> None:
    chain = "b" + ".x(1)" * 60
    module = read_java("A.java", f"class A {{ void f() {{ {chain}; }} }}")
    assert module is not None
    assert len(module.functions[0].calls) == 60
