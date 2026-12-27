"""Language-aware retrieval and exact, permission-sensitive file previews."""

import subprocess
from pathlib import Path

import pytest

from deep_coder.repo_map import RepositoryContext


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return RepositoryContext(tmp_path)


@pytest.mark.parametrize(
    "file,src,name,body,caller,link",
    [
        (
            "store.go",
            """package library
type Store[T any] struct { item T }
// func Fake() {}
func (s *Store[T]) Save(
    item T,
) error {
    fmt.Println(`}`)
    s.item = item
    return nil
}
func End() {}""",
            "Store.Save",
            (4, 10),
            "main.go",
            'package main\nimport (\n lib "host.test/app/library"\n)\nfunc main() {}',
        ),
        (
            "User.java",
            """package demo;
public final class User {
    @Override
    public <T> T load(
        T arg) {
        /* } void Fake() {} */
        String s = "}";
        return arg;
    }
    public void end() {}
}""",
            "User.load",
            (3, 9),
            "App.java",
            "import demo.User;\nclass App {}",
        ),
        (
            "lib.ts",
            """export class Cache<T> {
    async findByKey(
        key: T
    ): Promise<string> {
        const s = `}`;
        return /}/.test(s) ? "}" : "";
    }
}
// function Fake() {}
export const skip = () => null;""",
            "Cache.findByKey",
            (2, 7),
            "app.ts",
            "import {Cache as Local} from './lib.js';\nexport const app = new Local()",
        ),
        (
            "view.tsx",
            """import React from "react";
export const Panel = (
    props: Props,
) => (
    <div>{props.name}</div>
);
export default function Other() { return null }""",
            "Panel",
            (2, 6),
            "page.ts",
            "import {Panel} from './view';",
        ),
    ],
)
def test_scope_imports_and_selection(repo, file, src, name, body, caller, link):
    Path(file).write_text(src)
    Path(caller).write_text(link)
    for i in range(10):
        Path(f"noise{i}.py").write_text("def unrelated(): pass")
    view = repo.render("查找" + name, False)
    assert view.splitlines()[1].startswith(file)
    assert name + "@" + str(body[0]) in view
    assert caller in view and "noise" not in view and "Fake" not in view
    repo.command("add " + file + "#" + name)
    a, b = body
    expected = "\n".join(src.splitlines()[a - 1 : b])
    assert repo.selected().endswith(f"{file} L{a}-{b}\n{expected}")
    repo.render(name, False)
    assert repo.parsed == 0
    Path(file).write_text("\n" + src)
    repo.render(name, False)
    assert repo.parsed == 1
    assert f"L{a + 1}-{b + 1}" in repo.selected()


def test_go_interface_and_java_overload(repo):
    Path("store.go").write_text("type Writer interface {\n Write(data []byte) error\n}\n")
    repo.command("add store.go#Writer.Write")
    assert "L2-2" in repo.selected()
    Path("Store.java").write_text("class Store {\n void add(String x) {}\n void add(int x) {}\n}")
    with pytest.raises(ValueError, match="行范围"):
        repo.command("add Store.java#Store.add")
    repo.command("add Store.java:3")
    assert "int x" in repo.selected() and "String x" not in repo.selected()


def test_rank_exact_path_and_split_words(repo):
    Path("a.py").write_text("def new_user(): pass")
    Path("data.py").write_text("def loadUserProfile(): pass")
    for i in range(20):
        Path(f"other{i}.ts").write_text("export const flag = 1")
    view = repo.render("请修改data.py", False)
    assert view.splitlines()[1].startswith("data.py")
    view = repo.render("查找 load_user_profile", False)
    assert "loadUserProfile" in view and "other" not in view


def test_preview_no_guess_no_private_files_and_refresh(repo):
    source = Path("client.ts")
    source.write_text("// filler\n" * 400 + "export function getItem() { return 1 }\n")
    repo.render("getItem", False)
    assert not repo.focus("client.ts", "unknown")
    assert "return 1" in repo.focus("client.ts", "get_item")
    source.write_text("// filler\n" * 350 + "export function getItem() { return 2 }\n")
    snippet = repo.focus("client.ts", "getItem")
    assert "L351-351" in snippet and "return 2" in snippet and "filler" not in snippet
    source.write_text("export function getItem() {\n" + "  // long\n" * 200 + "}")
    assert "按范围读取" in repo.focus("client.ts", "getItem")
    Path("alias.ts").symlink_to(source)
    Path(".env.ts").write_text("private")
    for path in ("alias.ts", ".env.ts", "../client.ts", "missing.ts", "/etc/hosts"):
        assert not repo.focus(path, "getItem")
    subprocess.run(["git", "init", "-q"], check=True)
    Path(".gitignore").write_text("client.ts\n")
    assert not repo.focus("client.ts", "getItem")


def test_typescript_interface_implementation_and_exports(repo):
    Path("impl.ts").write_text(
        "export interface Api {\n  call(x: string): void;\n}\n"
        "export type Input = {x: string};\n"
        "export default async function load(x: Input): Promise<void> {\n  await api.call(x.x)\n}"
    )
    repo.render("Api", False)
    assert repo.entries["impl.ts"].symbols == {
        "Api": (1, 3),
        "Api.call": (2, 2),
        "Input": (4, 4),
        "load": (5, 7),
    }


def test_relative_imports_do_not_match_namesakes_or_field_types(repo):
    Path("ui").mkdir()
    Path("ui/chatPanel.ts").write_text(
        'import {Client} from "./client";\nexport class Panel { open() {} }'
    )
    Path("ui/client.ts").write_text(
        "export class Client {\n  private socket: Socket | null = null;\n  connect() {}\n}"
    )
    Path("client.ts").write_text("export class Other {}")
    Path("client.py").write_text("class Client: pass")
    Path("chat.py").write_text("def chat(): pass")
    view = repo.render("请修改ui/chatPanel.ts", False)
    assert "ui/client.ts" in view and "Client.socket@2" in view
    assert "Client.null" not in view and "client.py" not in view
    assert "Other" not in view and "chat.py" not in view
    assert "ui/chatPanel.ts" in repo.render("ui/client.ts", False)


def test_java_field_initializer_does_not_add_methods(repo):
    Path("App.java").write_text(
        "class App {\n private Logger log = Factory.getLogger(App.class);\n"
        ' @demo.Route("x")\n public void run() { log.info("hi"); }\n}'
    )
    repo.render("run", False)
    assert repo.entries["App.java"].symbols == {"App": (1, 5), "App.run": (3, 4)}
