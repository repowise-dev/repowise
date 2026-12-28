import json
import subprocess
import sys
from pathlib import Path


def test_reflections_annotation_marks_only_matching_listener_reachable(tmp_path: Path):
    files = {
        "demo/AutoListener.java": """
            package demo;
            public @interface AutoListener {}
        """,
        "other/AutoListener.java": """
            package other;
            public @interface AutoListener {}
        """,
        "demo/listeners/JoinListener.java": """
            package demo.listeners;
            import demo.AutoListener;

            @AutoListener
            public class JoinListener {}
        """,
        "unused/UnusedListener.java": """
            package unused;
            import other.AutoListener;

            @AutoListener
            public class UnusedListener {}
        """,
        "demo/Loader.java": """
            package demo;
            import org.reflections.Reflections;

            public class Loader {
                public static void main(String[] args) {
                    Reflections reflections = new Reflections("demo");
                    for (Class<?> listener :
                            reflections.getTypesAnnotatedWith(AutoListener.class)) {
                        System.out.println(listener.getName());
                    }
                }
            }
        """,
    }

    source_root = tmp_path / "src/main/java"
    for relative_path, source in files.items():
        path = source_root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source.strip() + "\n", encoding="utf-8")

    cli = Path(sys.executable).with_name("repowise")
    result = subprocess.run(
        [str(cli), "dead-code", ".", "--format", "json", "--min-confidence", "0.4"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    report = json.loads(result.stdout)

    def unreachable_paths(value):
        if isinstance(value, list):
            for item in value:
                yield from unreachable_paths(item)
        elif isinstance(value, dict):
            if value.get("kind") == "unreachable_file":
                yield value["file_path"]
            else:
                for item in value.values():
                    yield from unreachable_paths(item)

    unreachable = set(unreachable_paths(report))
    assert "src/main/java/unused/UnusedListener.java" in unreachable, unreachable
    assert "src/main/java/demo/listeners/JoinListener.java" not in unreachable, unreachable
