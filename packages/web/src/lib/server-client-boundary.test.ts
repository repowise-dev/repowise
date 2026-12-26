import { readFileSync, readdirSync, statSync } from "node:fs";
import path from "node:path";
import ts from "typescript";
import { describe, expect, it } from "vitest";
import { changeLabel } from "./changes";

const SRC = path.resolve(__dirname, "..");

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const full = path.join(dir, name);
    if (statSync(full).isDirectory()) return walk(full);
    return /\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name) ? [full] : [];
  });
}

const isClient = (source: string) => /^\s*(\/\/[^\n]*\n|\/\*[\s\S]*?\*\/\s*)*["']use client["']/.test(source);

const OPTIONS: ts.CompilerOptions = {
  moduleResolution: ts.ModuleResolutionKind.Bundler,
  module: ts.ModuleKind.ESNext,
  jsx: ts.JsxEmit.Preserve,
  paths: { "@/*": [`${SRC.replace(/\\/g, "/")}/*`] },
};

function resolveOwn(spec: string, from: string): string | null {
  const file = ts.resolveModuleName(spec, from, OPTIONS, ts.sys).resolvedModule?.resolvedFileName;
  return file && !file.includes("node_modules") && !file.endsWith(".d.ts") ? file : null;
}

const parse = (file: string) =>
  ts.createSourceFile(file, readFileSync(file, "utf8"), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);

/** The file that declares `name`, followed through barrel re-exports. */
function declaringFile(name: string, file: string): string | null {
  for (const s of parse(file).statements) {
    if (ts.isExportDeclaration(s) && s.moduleSpecifier) {
      const named = s.exportClause && ts.isNamedExports(s.exportClause)
        ? s.exportClause.elements.find((e) => e.name.text === name)
        : undefined;
      if (s.exportClause && !named) continue;
      const target = resolveOwn((s.moduleSpecifier as ts.StringLiteral).text, file);
      const found = target && declaringFile((named?.propertyName ?? named?.name)?.text ?? name, target);
      if (found) return found;
    } else if (ts.isVariableStatement(s)) {
      if (s.declarationList.declarations.some((d) => d.name.getText() === name)) return file;
    } else if ((ts.isFunctionDeclaration(s) || ts.isClassDeclaration(s)) && s.name?.text === name) {
      return file;
    }
  }
  return null;
}

/** Local component name to the file that declares it, for one module's named imports. */
function importedComponents(source: ts.SourceFile): Map<string, string> {
  const out = new Map<string, string>();
  for (const s of source.statements) {
    if (!ts.isImportDeclaration(s) || s.importClause?.isTypeOnly) continue;
    const bindings = s.importClause?.namedBindings;
    const target = resolveOwn((s.moduleSpecifier as ts.StringLiteral).text, source.fileName);
    if (!target || !bindings || !ts.isNamedImports(bindings)) continue;
    for (const e of bindings.elements) {
      const file = declaringFile((e.propertyName ?? e.name).text, target);
      if (file) out.set(e.name.text, file);
    }
  }
  return out;
}

const isFunction = (node: ts.Node | undefined) =>
  !!node && (ts.isArrowFunction(node) || ts.isFunctionExpression(node) || ts.isFunctionDeclaration(node));

/** Names a module gives to its own functions. */
function localFunctions(source: ts.SourceFile): Set<string> {
  const names = new Set<string>();
  const visit = (node: ts.Node) => {
    const holder = ts.isVariableDeclaration(node) ? node.initializer : node;
    const name = (node as ts.FunctionDeclaration | ts.VariableDeclaration).name;
    if (isFunction(holder) && name) names.add(name.getText());
    ts.forEachChild(node, visit);
  };
  visit(source);
  return names;
}

/**
 * Props of client components whose value is a function of a server module,
 * written in place or by name. Spreads and namespace tags are not read.
 */
function functionProps(source: ts.SourceFile, imports: Map<string, string>): string[] {
  const found: string[] = [];
  const local = localFunctions(source);
  const visit = (node: ts.Node) => {
    if (ts.isJsxAttribute(node) && node.initializer && ts.isJsxExpression(node.initializer)) {
      const tag = node.parent.parent.tagName.getText();
      const file = imports.get(tag);
      const value = node.initializer.expression;
      const passed = isFunction(value) || (!!value && ts.isIdentifier(value) && local.has(value.text));
      if (file && passed && isClient(readFileSync(file, "utf8"))) {
        found.push(`${path.basename(source.fileName)}: <${tag} ${node.name.getText()}>`);
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return found;
}

/**
 * A server component may render a client component, but calling a plain
 * function exported from a "use client" module throws at request time
 * ("Attempted to call X() from the server"). Every value a server file under
 * `app/` imports from a client module must therefore be a component.
 */
describe("server/client module boundary", () => {
  it("keeps SymbolPage href callbacks on the client with SymbolDetailBody", () => {
    const page = path.join(SRC, "../../ui/src/symbols/symbol-page.tsx");
    expect(isClient(readFileSync(page, "utf8"))).toBe(true);
  });

  it("server files under app/ import only components from client modules", () => {
    const offenders: string[] = [];
    for (const file of walk(path.join(SRC, "app"))) {
      const source = readFileSync(file, "utf8");
      if (isClient(source)) continue;
      for (const m of source.matchAll(/import\s+(type\s+)?\{([^}]*)\}\s+from\s+["'](@\/[^"']+)["']/g)) {
        if (m[1]) continue;
        const target = resolveOwn(m[3]!, file);
        if (!target || !isClient(readFileSync(target, "utf8"))) continue;
        for (const raw of m[2]!.split(",")) {
          const name = raw.trim();
          if (!name || name.startsWith("type ")) continue;
          const local = name.split(/\s+as\s+/)[0]!;
          if (!/^[A-Z]/.test(local)) offenders.push(`${path.relative(SRC, file)}: ${local} from ${m[3]}`);
        }
      }
    }
    expect(offenders).toEqual([]);
  });

  it("no server module hands a client component a function", () => {
    const queue = walk(path.join(SRC, "app"));
    const seen = new Set<string>();
    const offenders: string[] = [];
    for (let file = queue.pop(); file; file = queue.pop()) {
      const key = path.normalize(file);
      if (seen.has(key)) continue;
      seen.add(key);
      const source = parse(file);
      if (isClient(source.text)) continue;
      const imports = importedComponents(source);
      queue.push(...imports.values());
      offenders.push(...functionProps(source, imports));
    }
    // The walk has to reach the shared UI package, where most pages live.
    expect([...seen].some((f) => f.endsWith(path.join("symbols", "symbol-page.tsx")))).toBe(true);
    expect(offenders).toEqual([]);
  }, 60_000);

  it("keeps the change helpers in a module a server component can call", () => {
    expect(isClient(readFileSync(path.join(SRC, "lib/changes.ts"), "utf8"))).toBe(false);
    expect(changeLabel({ forge_ref: "#42", id: "pr-42" })).toBe("#42");
    expect(changeLabel({ forge_ref: null, id: "commit-0123456789abcdef0123" })).toBe("commit-0123456789ab");
  });
});
