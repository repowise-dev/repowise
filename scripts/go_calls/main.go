// Report direct calls between named functions in one build-selected Go package.
package main

import (
	"encoding/json"
	"fmt"
	"go/ast"
	"go/token"
	"go/types"
	"os"
	"path/filepath"

	"golang.org/x/tools/go/packages"
)

type location struct {
	File string
	Line int
}
type report struct {
	Complete []location
	Files    []string
	Edges    [][2]location
	Skipped  int
}

func main() {
	if len(os.Args) != 2 {
		panic("expected one package directory")
	}
	cfg := &packages.Config{Dir: os.Args[1], Mode: packages.LoadSyntax}
	pkgs, err := packages.Load(cfg, ".")
	if err != nil || packages.PrintErrors(pkgs) > 0 || len(pkgs) != 1 {
		fmt.Fprintln(os.Stderr, "cannot load package", err)
		os.Exit(1)
	}
	if err := json.NewEncoder(os.Stdout).Encode(compare(pkgs[0])); err != nil {
		panic(err)
	}
}

func collect(p *packages.Package, r *report, loc func(token.Pos) location) map[*types.Func]*ast.FuncDecl {
	funcs := map[*types.Func]*ast.FuncDecl{}
	for _, f := range p.Syntax {
		r.Files = append(r.Files, loc(f.Pos()).File)
		for _, decl := range f.Decls {
			fn, ok := decl.(*ast.FuncDecl)
			if !ok || fn.Body == nil {
				continue
			}
			if obj, ok := p.TypesInfo.Defs[fn.Name].(*types.Func); ok {
				funcs[obj] = fn
			}
		}
	}
	return funcs
}

func compare(p *packages.Package) report {
	loc := func(pos token.Pos) location {
		at := p.Fset.PositionFor(pos, false)
		return location{filepath.Base(at.Filename), at.Line}
	}
	r := report{}
	funcs := collect(p, &r, loc)
	for _, fn := range funcs {
		complete := true
		ast.Inspect(fn.Body, func(node ast.Node) bool {
			if _, ok := node.(*ast.FuncLit); ok {
				complete = false
				return false
			}
			call, ok := node.(*ast.CallExpr)
			if !ok {
				return true
			}
			target := callee(p.TypesInfo, call.Fun)
			if target == nil || funcs[target.Origin()] == nil {
				complete = false
				r.Skipped++
				return true
			}
			r.Edges = append(r.Edges, [2]location{loc(fn.Pos()), loc(funcs[target.Origin()].Pos())})
			return true
		})
		if complete {
			r.Complete = append(r.Complete, loc(fn.Pos()))
		}
	}
	return r
}

func callee(info *types.Info, expr ast.Expr) *types.Func {
	switch e := ast.Unparen(expr).(type) {
	case *ast.SelectorExpr:
		return callee(info, e.Sel)
	case *ast.Ident:
		fn, _ := info.Uses[e].(*types.Func)
		return fn
	case *ast.IndexExpr:
		if info.Types[e.X].IsType() {
			return nil
		}
		return callee(info, e.X)
	case *ast.IndexListExpr:
		return callee(info, e.X)
	}
	return nil
}
