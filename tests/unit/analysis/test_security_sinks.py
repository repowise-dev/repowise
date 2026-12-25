"""SQL, command, deserialization and TLS sinks read from Java and C# syntax trees."""

from __future__ import annotations

import pytest

from repowise.core.analysis.security_scan import scan_source


def _java(body: str, *, parameters: str = "String id", extra: str = "") -> str:
    return f"class Dao {{\n{extra}\nvoid run(Statement s, {parameters}) throws Exception {{\n{body}\n}}\n}}\n"


def _csharp(body: str, *, parameters: str = "string id", extra: str = "") -> str:
    return f"class Dao {{\n{extra}\nvoid Run(SqlConnection c, {parameters}) {{\n{body}\n}}\n}}\n"


def _found(path: str, source: str) -> list[tuple[str, str]]:
    return [(f["kind"], f["severity"]) for f in scan_source(path, source)]


SQL = [("concat_sql", "med")]
COMMAND = [("exec_call", "high")]
DESERIALIZED = [("unsafe_deserialization", "med")]
TLS = [("tls_verify_false", "med")]


class TestJavaSql:
    @pytest.mark.parametrize(
        "body",
        [
            's.executeQuery("SELECT * FROM users WHERE id = " + id);',
            's.executeUpdate("DELETE FROM users WHERE id = \'" + id + "\'");',
            'conn.prepareStatement("UPDATE users SET name = \'" + id + "\' WHERE id = 1");',
            'String sql = "SELECT * FROM t WHERE n = \'" + id + "\'"; jdbc.queryForList(sql);',
            'String sql = "SELECT * FROM t"; sql += " WHERE n = \'" + id + "\'"; s.execute(sql);',
            's.executeQuery(String.format("SELECT * FROM t WHERE n = \'%s\'", id));',
            'em.createNativeQuery("SELECT * FROM t WHERE n LIKE \'%" + id.trim() + "%\'");',
            's.execute("INSERT INTO t VALUES (1, \'" + id + "\')");',
            's.executeQuery("SELECT * FROM t "\n  + "WHERE n = \'"\n  + id + "\'");',
        ],
    )
    def test_a_value_built_into_the_text_is_reported(self, body: str) -> None:
        assert _found("src/Dao.java", _java(body)) == SQL

    @pytest.mark.parametrize(
        "body",
        [
            's.executeQuery("SELECT * FROM users WHERE id = 1");',
            's.executeQuery("SELECT * FROM users " + "WHERE id = 1");',
            's.executeQuery("SELECT * FROM users WHERE kind = " + KIND);',
            's.executeQuery("SELECT * FROM users WHERE kind = \'" + Kinds.ADMIN + "\'");',
            'conn.prepareStatement("SELECT * FROM users WHERE id = ?");',
            # A table or a column cannot be bound.
            's.executeQuery("SELECT * FROM " + id + " WHERE a = 1");',
            's.executeQuery("SELECT * FROM a, b WHERE a.x = " + id + ".x");',
            's.executeQuery("SELECT * FROM t WHERE n IN (" + id + ")");',
            # Escaped, or no SQL at all.
            's.executeQuery("SELECT * FROM t WHERE n = \'" + escapeSql(id) + "\'");',
            'cache.update("user = " + id);',
            'log.info("SELECT * FROM t WHERE n = " + id);',
            # Set again: which text is sent is not known.
            'String q = "SELECT * FROM t WHERE n = \'" + id + "\'"; q = other(); s.execute(q);',
        ],
    )
    def test_a_constant_an_identifier_or_a_parameter_is_not(self, body: str) -> None:
        extra = 'static final String KIND = "admin";'
        assert _found("src/Dao.java", _java(body, extra=extra)) == []

    @pytest.mark.parametrize("kind", ["int", "long", "Long", "UUID", "boolean", "Status"])
    def test_a_value_that_cannot_hold_sql_is_not(self, kind: str) -> None:
        body = 's.executeQuery("SELECT * FROM t WHERE id = \'" + id + "\'");'
        assert _found("src/Dao.java", _java(body, parameters=f"{kind} id")) == []

    @pytest.mark.parametrize(
        "body",
        [
            's.executeQuery("SELECT * FROM t WHERE a = \'" + (int) o + "\'");',
            'for (var x : ids) s.executeQuery("SELECT * FROM t WHERE a = \'" + x + "\'");',
            'var n = repo.count(); s.executeQuery("SELECT * FROM t WHERE a = \'" + n + "\'");',
            'IntConsumer f = id -> s.executeQuery("SELECT * FROM t WHERE a = \'" + id + "\'");',
        ],
    )
    def test_a_value_of_a_number_or_no_known_type_is_not(self, body: str) -> None:
        source = _java(body, parameters="String id, Object o, List<Integer> ids")
        assert _found("src/Dao.java", source) == []

    def test_the_finding_spans_the_built_text(self) -> None:
        source = _java('String sql = "SELECT * FROM t "\n+ "WHERE n = \'" + id + "\'";\ns.execute(sql);')
        (finding,) = scan_source("src/Dao.java", source)
        assert (finding["line"], finding["end_line"]) == (4, 5)

    def test_locals_that_build_each_other_end(self) -> None:
        body = 'String a = "SELECT 1 FROM t"; String b = "x"; a += b; b += a; a += b; s.execute(a);'
        assert _found("src/Dao.java", _java(body)) == []


class TestCSharpSql:
    @pytest.mark.parametrize(
        "body",
        [
            'new SqlCommand("SELECT * FROM users WHERE id = " + id, c);',
            'new SqlCommand($"SELECT * FROM users WHERE id = {id}", c);',
            'new SqlCommand($@"SELECT * FROM users WHERE id = \'{id}\'", c);',
            'cmd.CommandText = "SELECT * FROM users WHERE id = \'" + id + "\'";',
            'var cmd = new SqlCommand { CommandText = $"DELETE FROM users WHERE id = \'{id}\'" };',
            'cmd.CommandText = string.Format("SELECT * FROM t WHERE n = \'{0}\'", id);',
            'db?.Query<User>($"SELECT * FROM users WHERE id = \'{id}\'");',
            'ctx.Users.FromSqlRaw($"SELECT * FROM users WHERE id = \'{id}\'");',
        ],
    )
    def test_a_value_built_into_the_text_is_reported(self, body: str) -> None:
        assert _found("src/Dao.cs", _csharp(body)) == SQL

    @pytest.mark.parametrize(
        "body",
        [
            'new SqlCommand("SELECT * FROM users WHERE id = @id", c);',
            'new SqlCommand($"SELECT * FROM users WHERE kind = \'{Kind}\'", c);',
            'new SqlCommand($"SELECT * FROM users WHERE kind = \'{nameof(Dao)}\'", c);',
            'new SqlCommand($"SELECT * FROM {id} WHERE kind = 1", c);',
            # EF Core turns an interpolated string here into parameters.
            'ctx.Users.FromSqlInterpolated($"SELECT * FROM users WHERE id = \'{id}\'");',
            'db.Query($"SELECT * FROM t WHERE a = {(int)id}");',
            'db.Query($"SELECT * FROM t WHERE a = \'{Constants.Aliases.Label}\'");',
            'db.Query($"SELECT * FROM t WHERE a IN (\'{string.Join("\',\'", ids)}\')");',
            'ids.ForEach(id => db.Execute($"DELETE FROM t WHERE a = \'{id}\'"));',
            'ctx.Database.ExecuteSql($"DELETE FROM users WHERE id = \'{id}\'");',
        ],
    )
    def test_a_constant_an_identifier_or_a_parameter_is_not(self, body: str) -> None:
        assert _found("src/Dao.cs", _csharp(body, extra='const string Kind = "admin";')) == []


class TestProcesses:
    @pytest.mark.parametrize(
        "body",
        [
            'Runtime.getRuntime().exec("sh -c " + id);',
            'Runtime.getRuntime().exec("rm" + " -rf " + id);',
            'Runtime.getRuntime().exec(new String[] {"sh", "-c", "ls " + id});',
            'new ProcessBuilder("sh", "-c", id).start();',
            'new ProcessBuilder(List.of("/bin/bash", "-lc", id)).start();',
            'String[] argv = {"cmd.exe", "/c", id}; new ProcessBuilder(argv).start();',
        ],
    )
    def test_java_shell_text_from_a_value_is_reported(self, body: str) -> None:
        assert _found("src/Run.java", _java(body)) == COMMAND

    @pytest.mark.parametrize(
        "body",
        [
            'Runtime.getRuntime().exec("git status");',
            'Runtime.getRuntime().exec("kill -9 " + pid);',
            'new ProcessBuilder("sh", "-c", "ls /tmp").start();',
            'new ProcessBuilder("git", "log", id).start();',
            'new ProcessBuilder("chmod +x " + id).start();',
            'new ProcessBuilder("sh", "run.sh", id).start();',
            "new ProcessBuilder(argv).start();",
            'db.exec("sh -c " + id);',
        ],
    )
    def test_java_constant_or_separate_arguments_are_not(self, body: str) -> None:
        assert _found("src/Run.java", _java(body, parameters="String id, int pid, List argv")) == []

    @pytest.mark.parametrize(
        "body",
        [
            'Process.Start("cmd.exe", "/c " + id);',
            'Process.Start("cmd.exe", "/" + "c " + id);',
            'Process.Start(new ProcessStartInfo("powershell", $"-Command {id}"));',
            'var i = new ProcessStartInfo { FileName = "/bin/bash", Arguments = $"-c \\"{id}\\"" };',
            'var info = new ProcessStartInfo(); info.FileName = "cmd"; info.Arguments = "/c " + id;',
        ],
    )
    def test_csharp_shell_text_from_a_value_is_reported(self, body: str) -> None:
        assert _found("src/Run.cs", _csharp(body)) == COMMAND

    @pytest.mark.parametrize(
        "body",
        [
            'Process.Start("cmd.exe", "/c dir");',
            "Process.Start(id);",
            'Process.Start("git", "log " + id);',
            'var info = new ProcessStartInfo(); info.FileName = "git"; info.Arguments = "/c " + id;',
        ],
    )
    def test_csharp_constant_or_plain_program_is_not(self, body: str) -> None:
        assert _found("src/Run.cs", _csharp(body)) == []


class TestDeserialization:
    @pytest.mark.parametrize(
        ("path", "source"),
        [
            ("src/A.java", _java("new ObjectInputStream(in).readObject();", parameters="InputStream in")),
            ("src/A.cs", _csharp("new BinaryFormatter().Deserialize(s);", parameters="Stream s")),
            ("src/A.cs", _csharp("var f = new BinaryFormatter(); f.Deserialize(s);", parameters="Stream s")),
        ],
    )
    def test_an_untyped_reader_is_reported(self, path: str, source: str) -> None:
        assert _found(path, source) == DESERIALIZED

    @pytest.mark.parametrize(
        ("path", "body"),
        [
            # A filter, a narrowed reader, and a copy of the program's own object.
            ("src/A.java", "var o = new ObjectInputStream(in); o.setObjectInputFilter(f); o.readObject();"),
            ("src/A.java", "new ObjectInputStream(in) { Class resolveClass(D d) { return ok(d); } };"),
            ("src/A.java", "new ObjectOutputStream(b).writeObject(x); new ObjectInputStream(in).readObject();"),
            ("src/A.java", "in.defaultReadObject();"),
            ("src/A.cs", "JsonSerializer.Deserialize<User>(s);"),
            ("src/A.cs", "var f = new XmlSerializer(typeof(User)); f.Deserialize(s);"),
        ],
    )
    def test_a_filtered_or_typed_reader_is_not(self, path: str, body: str) -> None:
        source = _java(body, parameters="InputStream in") if path.endswith(".java") else _csharp(body)
        assert _found(path, source) == []


_MANAGER = (
    "new X509TrustManager() {\n"
    "  public void checkClientTrusted(X509Certificate[] c, String a) {}\n"
    "  public void checkServerTrusted(X509Certificate[] c, String a) { BODY }\n"
    "}"
)


class TestTls:
    @pytest.mark.parametrize(
        ("path", "source"),
        [
            ("src/T.java", _java("conn.setHostnameVerifier((h, s) -> true);")),
            ("src/T.java", _java("HostnameVerifier v = (h, s) -> { return true; };")),
            ("src/T.java", _java("client.setSSLHostnameVerifier(NoopHostnameVerifier.INSTANCE);")),
            ("src/T.java", _java("b.loadTrustMaterial(null, (TrustStrategy) (c, a) -> true);")),
            ("src/T.java", _java("init(" + _MANAGER.replace("BODY", "// all trusted\n") + ");")),
            ("src/T.java", "class V implements HostnameVerifier {\n"
                           "  @Override\n  public boolean verify(String h, SSLSession s) { return true; }\n}\n"),
            ("src/T.cs", _csharp("handler.ServerCertificateCustomValidationCallback = (m, c, h, e) => true;")),
            ("src/T.cs", _csharp("S.ServerCertificateValidationCallback += delegate { return true; };")),
            ("src/T.cs", _csharp("S.ServerCertificateValidationCallback = Accept;",
                                 extra="static bool Accept(object s) { return true; }")),
            ("src/T.cs", _csharp("new SslStream(s, false, (a, b, c, d) => true);")),
            ("src/T.cs", _csharp("var h = new H { ServerCertificateCustomValidationCallback = "
                                 "HttpClientHandler.DangerousAcceptAnyServerCertificateValidator };")),
        ],
    )  # fmt: skip
    def test_a_check_that_accepts_everything_is_reported(self, path: str, source: str) -> None:
        assert _found(path, source) == TLS

    @pytest.mark.parametrize(
        ("path", "source"),
        [
            ("src/T.java", _java("conn.setHostnameVerifier((h, s) -> h.equals(id));")),
            ("src/T.java", _java("conn.setHostnameVerifier(verifier);")),
            ("src/T.java", _java("HostnameVerifier ok = strict(); c.setHostnameVerifier(ok);",
                                 extra="boolean ok(String h, S s) { return true; }")),
            ("src/T.java", _java("list.removeIf(x -> true);")),
            ("src/T.java", _java("init(" + _MANAGER.replace("BODY", "base.checkServerTrusted(c, a);") + ");")),
            ("src/T.cs", _csharp("S.ServerCertificateValidationCallback = (a, b, c, e) => e == Errors.None;")),
            ("src/T.cs", _csharp("items.RemoveAll(x => true);")),
        ],
    )
    def test_a_real_check_is_not(self, path: str, source: str) -> None:
        assert _found(path, source) == []

    def test_the_finding_is_on_the_methods_name(self) -> None:
        source = "class V implements HostnameVerifier {\n  @Override\n  public boolean verify(String h, S s) { return true; }\n}\n"
        assert [f["line"] for f in scan_source("src/V.java", source)] == [3]


class TestOrigin:
    _SOURCE = _java('s.executeQuery("SELECT * FROM t WHERE n = \'" + id + "\'");')

    def test_a_test_file_rates_low(self) -> None:
        assert _found("src/test/java/DaoTest.java", self._SOURCE) == [("concat_sql", "low")]

    def test_generated_code_is_not_read(self) -> None:
        assert _found("src/Dao.java", "// Code generated by x. DO NOT EDIT.\n" + self._SOURCE) == []

    def test_source_that_does_not_parse_is_no_error(self) -> None:
        assert _found("src/Dao.java", 'class { "SELECT * FROM t " + (((\n ProcessBuilder') == []
