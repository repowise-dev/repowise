package main

import (
	"go/ast"
	"go/parser"
	"go/token"
	"go/types"
	"testing"

	"golang.org/x/tools/go/packages"
)

func TestPromotedCallAndIndirectExclusion(t *testing.T) {
	fset := token.NewFileSet()
	file, err := parser.ParseFile(fset, "sample.go", `package sample
type A struct{}
func (a A) Do() {}
type B struct{ A }
func Run(b B) { b.Do(); f := b.Do; f() }
`, 0)
	if err != nil {
		t.Fatal(err)
	}
	info := &types.Info{Defs: map[*ast.Ident]types.Object{}, Uses: map[*ast.Ident]types.Object{}}
	if _, err := new(types.Config).Check("sample", fset, []*ast.File{file}, info); err != nil {
		t.Fatal(err)
	}
	r := compare(&packages.Package{Fset: fset, Syntax: []*ast.File{file}, TypesInfo: info})
	if len(r.Complete) != 1 || r.Complete[0].Line != 3 {
		t.Fatal(r.Complete)
	}
	if len(r.Edges) != 1 || r.Edges[0][0].Line != 5 || r.Edges[0][1].Line != 3 || r.Skipped != 1 {
		t.Fatal(r)
	}
}
