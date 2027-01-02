// Rewrites a C# project's files so that they report what runs. pyflowlens builds
// this with the compiler that comes with the .NET SDK, and the project's build
// runs it just before compiling:
//
//   pyflowlens-rewriter <request file> <list of files to compile>
//
// Text is only inserted on existing lines, and each rewritten file starts with a
// #line directive, so errors and debuggers still point at the original file.
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using Microsoft.CodeAnalysis;
using Microsoft.CodeAnalysis.CSharp;
using Microsoft.CodeAnalysis.CSharp.Syntax;
using Microsoft.CodeAnalysis.Text;

internal static class Program
{
    private static int Main(string[] args)
    {
        var request = File.ReadAllLines(args[0]).Where(line => line.Contains('='))
            .ToLookup(line => line.Substring(0, line.IndexOf('=')), line => line.Substring(line.IndexOf('=') + 1));
        var files = request["compile"].ToList();
        try
        {
            files = Project.Rewrite(request, Path.GetDirectoryName(Path.GetFullPath(args[1])));
        }
        catch (Exception problem)
        {
            Warn("recording problem: could not rewrite this project: " + problem.Message);
        }
        File.WriteAllLines(args[1], files);
        return 0;
    }

    // MSBuild shows lines of this shape, and `dotnet run` hides the others.
    internal static void Warn(string text) =>
        Console.WriteLine("pyflowlens : warning PFL001: " + text.Replace('\r', ' ').Replace('\n', ' '));
}

internal static class Project
{
    internal static List<string> Rewrite(ILookup<string, string> request, string output)
    {
        string One(string key) => request[key].FirstOrDefault() ?? "";
        var paths = request["compile"].ToList();
        var root = Environment.GetEnvironmentVariable("PYFLOWLENS_ROOT");
        if (string.IsNullOrEmpty(root)) root = Path.GetDirectoryName(One("project"));

        var version = LanguageVersion.Default;
        if (One("lang") != "" && LanguageVersionFacts.TryParse(One("lang"), out var named)) version = named;
        var parse = new CSharpParseOptions(version).WithPreprocessorSymbols(
            One("define").Split(new[] { ';', ',', ' ' }, StringSplitOptions.RemoveEmptyEntries));
        SyntaxTree Read(string text, string path) => CSharpSyntaxTree.ParseText(text, parse, path, Encoding.UTF8);

        var trees = new Dictionary<string, SyntaxTree>();
        foreach (var path in paths.Where(File.Exists))
        {
            using var stream = File.OpenRead(path);
            trees[path] = Read(SourceText.From(stream).ToString(), path);
        }
        var kind = One("output").EndsWith("Exe", StringComparison.OrdinalIgnoreCase)
            ? OutputKind.ConsoleApplication : OutputKind.DynamicallyLinkedLibrary;
        var nullable = One("nullable").Equals("enable", StringComparison.OrdinalIgnoreCase)
            ? NullableContextOptions.Enable : NullableContextOptions.Disable;
        var options = new CSharpCompilationOptions(kind, allowUnsafe: true, nullableContextOptions: nullable);
        var compilation = CSharpCompilation.Create(One("assembly"), trees.Values,
            request["ref"].Where(File.Exists).Select(path => MetadataReference.CreateFromFile(path)), options);

        var changed = new Dictionary<string, string>();
        foreach (var (path, tree) in trees.Select(pair => (pair.Key, pair.Value)))
        {
            if (!Recordable(root, path, tree)) continue;
            var rewriter = new Rewriter(compilation.GetSemanticModel(tree), path);
            var code = rewriter.Apply(tree);
            if (code != null) changed[path] = code;
        }
        if (changed.Count == 0) return paths;

        // Never break someone's build: check the result, and leave alone any file
        // that would not compile. Errors the project already has do not count, as
        // source generators can complete code that looks unfinished from here.
        var runtimePath = Path.Combine(output, "PyFlowLensRuntime.cs");
        var runtime = File.ReadAllText(Environment.GetEnvironmentVariable("PYFLOWLENS_CSHARP_RUNTIME"));
        var before = compilation.AddSyntaxTrees(Read(runtime, runtimePath));
        string Key(Diagnostic d) => d.Location.SourceTree?.FilePath + "|" + d.Id + "|" + d.GetMessage();
        IEnumerable<Diagnostic> Errors(Compilation c) =>
            c.GetDiagnostics().Where(d => d.Severity == DiagnosticSeverity.Error);
        var known = new HashSet<string>(Errors(before).Select(Key));
        while (changed.Count > 0)
        {
            var after = before;
            foreach (var pair in changed)
                after = after.ReplaceSyntaxTree(trees[pair.Key], Read(pair.Value, pair.Key));
            var fresh = Errors(after).Where(d => !known.Contains(Key(d))).ToList();
            if (fresh.Count == 0) break;
            var blame = fresh.Select(d => d.Location.SourceTree?.FilePath ?? "").Distinct().ToList();
            if (blame.Any(path => !changed.ContainsKey(path)))
            {
                Program.Warn($"recording problem: not recording this project: {fresh[0].Id} {fresh[0].GetMessage()}");
                return paths;
            }
            foreach (var path in blame)
            {
                var error = fresh.First(d => d.Location.SourceTree?.FilePath == path);
                Program.Warn($"not recording {Path.GetRelativePath(root, path)}: {error.Id} {error.GetMessage()}");
                changed.Remove(path);
            }
        }
        if (changed.Count == 0) return paths;

        Directory.CreateDirectory(output);
        File.WriteAllText(runtimePath, runtime, Encoding.UTF8);
        var result = new List<string> { runtimePath };
        for (int i = 0; i < paths.Count; i++)
        {
            if (!changed.TryGetValue(paths[i], out var code)) { result.Add(paths[i]); continue; }
            var copy = Path.Combine(output, i.ToString(), Path.GetFileName(paths[i]));
            Directory.CreateDirectory(Path.GetDirectoryName(copy));
            File.WriteAllText(copy, WithHeader(paths[i], code), Encoding.UTF8);
            result.Add(copy);
        }
        return result;
    }

    private static bool Recordable(string root, string path, SyntaxTree tree)
    {
        var inside = Path.GetRelativePath(root, path);
        if (Path.IsPathRooted(inside) || inside.StartsWith("..")) return false;
        var parts = inside.Split(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
        if (parts.Take(parts.Length - 1).Any(p => p == "obj" || p == "bin" || p == "node_modules" || p.StartsWith(".")))
            return false;
        var generated = new[] { ".g.cs", ".g.i.cs", ".designer.cs", ".assemblyinfo.cs", ".assemblyattributes.cs" };
        if (generated.Any(end => path.EndsWith(end, StringComparison.OrdinalIgnoreCase))) return false;
        var start = tree.GetText().ToString(new TextSpan(0, Math.Min(400, tree.Length)));
        return !start.Contains("<auto-generated");
    }

    // "#!" and "#:" lines of a single-file app have to stay first.
    private static string WithHeader(string path, string code)
    {
        int at = 0, line = 1;
        while (at + 1 < code.Length && code[at] == '#' && (code[at + 1] == '!' || code[at + 1] == ':'))
        {
            int end = code.IndexOf('\n', at);
            if (end < 0) break;
            at = end + 1;
            line++;
        }
        return code.Substring(0, at) + $"#pragma warning disable\n#line {line} \"{path}\"\n" + code.Substring(at);
    }
}

internal sealed class Rewriter : CSharpSyntaxWalker
{
    // The function (or the top-level statements) being rewritten.
    private sealed class Scope
    {
        public string Frame;          // the local that holds this function's frame
        public SyntaxNode Node;
        public string Returns;        // type argument for Ret, or null to infer it
        public bool Void, KeepReturns, Top;
        public bool This;             // an instance method of a class, so `this` is shown
        public bool Suspends;         // may stop at an await or yield, which a ref local cannot outlive
        public HashSet<string> Uses;  // names mentioned inside, for captured variables
    }

    private readonly SemanticModel model;
    private readonly string file;
    private readonly List<(int At, int Length, string Text)> edits = new List<(int, int, string)>();
    private Scope scope;
    private int functions;

    internal Rewriter(SemanticModel model, string path)
    {
        this.model = model;
        file = Quote(path);
    }

    internal string Apply(SyntaxTree tree)
    {
        Visit(tree.GetRoot());
        if (edits.Count == 0) return null;
        var source = tree.GetText().ToString();
        var result = new StringBuilder();
        int done = 0;
        // At one spot: insertions in the order they were made, then replacements.
        foreach (var edit in edits.Select((e, order) => (e, order)).OrderBy(x => x.e.At)
                     .ThenBy(x => x.e.Length > 0 ? 1 : 0).ThenBy(x => x.order).Select(x => x.e))
        {
            result.Append(source, done, edit.At - done).Append(edit.Text);
            done = edit.At + edit.Length;
        }
        return result.Append(source, done, source.Length - done).ToString();
    }

    private static string Quote(string text) => SymbolDisplay.FormatLiteral(text, true);
    private static int LineOf(SyntaxNode node) => node.GetLocation().GetLineSpan().StartLinePosition.Line + 1;
    private static int LineOf(SyntaxToken token) => token.GetLocation().GetLineSpan().StartLinePosition.Line + 1;
    private void Insert(int at, string text) => edits.Add((at, 0, text));
    private void Replace(SyntaxToken token, string text) => edits.Add((token.SpanStart, token.Span.Length, text));

    // ---- variables ---------------------------------------------------------

    private static ITypeSymbol TypeOf(ISymbol symbol) =>
        symbol is ILocalSymbol local ? local.Type : symbol is IParameterSymbol parameter ? parameter.Type : null;

    private static bool Showable(ISymbol symbol)
    {
        var type = TypeOf(symbol);
        return type != null && !type.IsRefLikeType && type.TypeKind != TypeKind.Pointer
            && type.TypeKind != TypeKind.FunctionPointer && symbol.Name.Length > 0
            && !symbol.Name.StartsWith("__pf") && !(symbol is IParameterSymbol { IsThis: true });
    }

    private static string Escaped(string name) =>
        SyntaxFacts.GetKeywordKind(name) != SyntaxKind.None ? "@" + name : name;

    // ,"name",(object)name for each, ready to follow other arguments.
    private const string ThisPair = ",\"this\",(object)this";

    private static string Pairs(IEnumerable<ISymbol> symbols) =>
        string.Concat(symbols.Take(30).Select(s => $",{Quote(s.Name)},(object){Escaped(s.Name)}"));

    // The variables that certainly have a value before (or after) a statement.
    private string Variables(StatementSyntax statement, bool after = false)
    {
        var flow = model.AnalyzeDataFlow(statement);
        if (flow == null || !flow.Succeeded) return "";
        int position = after ? statement.Span.End : statement.SpanStart;
        var found = new List<ISymbol>();
        foreach (var symbol in after ? flow.DefinitelyAssignedOnExit : flow.DefinitelyAssignedOnEntry)
        {
            if (!Showable(symbol) || symbol.DeclaringSyntaxReferences.Length == 0) continue;
            var declared = symbol.DeclaringSyntaxReferences[0];
            if (declared.SyntaxTree != statement.SyntaxTree) continue;
            // Constants, and everything in code that cannot be reached, count as
            // assigned even above their declaration, where they cannot be named.
            if (symbol is ILocalSymbol && declared.Span.Start >= position) continue;
            if (symbol is ILocalSymbol { IsRef: true } && scope.Suspends) continue;
            bool mine = scope.Node.Span.Contains(declared.Span);
            // Reading an outer variable would capture it, so only those the code already uses.
            if (!mine && (!scope.Uses.Contains(symbol.Name)
                          || symbol is IParameterSymbol { RefKind: not RefKind.None })) continue;
            var visible = model.LookupSymbols(position, name: symbol.Name);
            if (visible.Any(v => SymbolEqualityComparer.Default.Equals(v, symbol))) found.Add(symbol);
        }
        return Pairs(found.OrderBy(s => s.DeclaringSyntaxReferences[0].Span.Start)) + (scope.This ? ThisPair : "");
    }

    private string LineCall(int line, StatementSyntax at) => $"{scope.Frame}.Line({line}{Variables(at)});";

    // ---- statements ----------------------------------------------------------

    private static bool Counts(StatementSyntax statement) =>
        !(statement is BlockSyntax || statement is LocalFunctionStatementSyntax || statement is EmptyStatementSyntax);

    private void Statements(SyntaxList<StatementSyntax> list)
    {
        foreach (var statement in list)
        {
            if (scope != null && Counts(statement))
                Insert(statement.SpanStart, LineCall(LineOf(statement), statement));
            Visit(statement);
        }
    }

    public override void VisitBlock(BlockSyntax node) => Statements(node.Statements);

    public override void VisitSwitchSection(SwitchSectionSyntax node)
    {
        foreach (var label in node.Labels) Visit(label);
        Statements(node.Statements);
    }

    // The body of an if or a loop, which may or may not have braces.
    private void Embedded(StatementSyntax body, string first = "")
    {
        if (scope == null) { Visit(body); return; }
        if (body is BlockSyntax block)
        {
            if (first != "") Insert(block.OpenBraceToken.Span.End, first);
            Visit(block);
            return;
        }
        Insert(body.SpanStart, "{" + first + (Counts(body) ? LineCall(LineOf(body), body) : ""));
        Visit(body);
        Insert(body.Span.End, "}");
    }

    // The loop's own line is reported again at the top of every turn.
    private void Loop(StatementSyntax loop, StatementSyntax body)
    {
        var first = body is BlockSyntax block ? block.Statements.FirstOrDefault(Counts) : body;
        Embedded(body, scope != null && first != null ? LineCall(LineOf(loop), first) : "");
    }

    public override void VisitIfStatement(IfStatementSyntax node)
    {
        Visit(node.Condition);
        Embedded(node.Statement);
        if (node.Else != null) Embedded(node.Else.Statement);
    }

    public override void VisitForStatement(ForStatementSyntax node)
    {
        foreach (var child in node.ChildNodes().Where(c => c != node.Statement)) Visit(child);
        Loop(node, node.Statement);
    }

    public override void VisitForEachStatement(ForEachStatementSyntax node)
    {
        Visit(node.Expression);
        Loop(node, node.Statement);
    }

    public override void VisitForEachVariableStatement(ForEachVariableStatementSyntax node)
    {
        Visit(node.Expression);
        Loop(node, node.Statement);
    }

    public override void VisitWhileStatement(WhileStatementSyntax node)
    {
        Visit(node.Condition);
        Loop(node, node.Statement);
    }

    public override void VisitDoStatement(DoStatementSyntax node)
    {
        Loop(node, node.Statement);
        Visit(node.Condition);
    }

    public override void VisitUsingStatement(UsingStatementSyntax node)
    {
        Visit(node.Declaration);
        Visit(node.Expression);
        Embedded(node.Statement);
    }

    public override void VisitLockStatement(LockStatementSyntax node)
    {
        Visit(node.Expression);
        Embedded(node.Statement);
    }

    public override void VisitFixedStatement(FixedStatementSyntax node)
    {
        Visit(node.Declaration);
        Embedded(node.Statement);
    }

    // ---- leaving and pausing -------------------------------------------------

    private string RetCall(int line) =>
        $"{scope.Frame}.{(scope.Top ? "Quit" : "Ret")}{(scope.Returns == null ? "" : "<" + scope.Returns + ">")}({line},(";

    // Wraps `value` so that its result is noted on the way past.
    private void Wrap(ExpressionSyntax value, string opening, string closing)
    {
        // A dynamic argument would turn the whole call into a dynamic one.
        bool dynamic = model.GetTypeInfo(value).Type?.TypeKind == TypeKind.Dynamic && scope.Returns != null;
        Insert(value.SpanStart, " " + opening + (dynamic ? $"({scope.Returns})(" : ""));
        Visit(value);
        Insert(value.Span.End, (dynamic ? ")" : "") + closing);
    }

    public override void VisitReturnStatement(ReturnStatementSyntax node)
    {
        if (scope == null || scope.KeepReturns || node.Expression is RefExpressionSyntax)
        {
            base.VisitReturnStatement(node);
        }
        else if (node.Expression == null)
        {
            var leave = scope.Top ? $"{scope.Frame}.Exit();" : "";
            Insert(node.SpanStart, $"{{{scope.Frame}.Done({Variables(node).TrimStart(',')});{leave}");
            Insert(node.Span.End, "}");
        }
        else
        {
            var variables = Variables(node);
            Wrap(node.Expression, RetCall(LineOf(node)), ")" + variables + ")");
        }
    }

    public override void VisitYieldStatement(YieldStatementSyntax node)
    {
        if (scope == null || node.Expression == null) { base.VisitYieldStatement(node); return; }
        var type = scope.Returns == null ? "" : "<" + scope.Returns + ">";
        Insert(node.SpanStart, "{");
        Wrap(node.Expression, $"{scope.Frame}.Yield{type}({LineOf(node)},(", "))");
        Insert(node.Span.End, $"{scope.Frame}.Resume();}}");
    }

    public override void VisitAwaitExpression(AwaitExpressionSyntax node)
    {
        var result = model.GetTypeInfo(node).Type;
        var awaited = model.GetTypeInfo(node.Expression).Type;
        if (scope == null || awaited == null || awaited.TypeKind == TypeKind.Dynamic || awaited.TypeKind == TypeKind.Error
            || result?.TypeKind == TypeKind.Dynamic || result?.IsRefLikeType == true)
        {
            base.VisitAwaitExpression(node);
            return;
        }
        var pause = $" {scope.Frame}.Pause({LineOf(node)},(";
        bool nothing = result == null || result.SpecialType == SpecialType.System_Void;
        if (nothing && !(node.Parent is ExpressionStatementSyntax))
        {
            base.VisitAwaitExpression(node);
            return;
        }
        if (!nothing) Insert(node.SpanStart, $"{scope.Frame}.Resume(");
        Insert(node.Expression.SpanStart, pause);
        Visit(node.Expression);
        Insert(node.Expression.Span.End, "))");
        if (nothing) Insert(node.Parent.Span.End, $"{scope.Frame}.Resume();");
        else Insert(node.Span.End, ")");
    }

    // ---- top-level statements ------------------------------------------------

    private static HashSet<string> NamesIn(SyntaxNode node) => new HashSet<string>(
        node.DescendantNodes().OfType<IdentifierNameSyntax>().Select(i => i.Identifier.ValueText));

    public override void VisitCompilationUnit(CompilationUnitSyntax node)
    {
        var top = node.Members.OfType<GlobalStatementSyntax>().ToList();
        if (top.Count > 0)
        {
            scope = new Scope { Frame = "__pf0", Node = node, Returns = "int", Top = true, Suspends = true, Uses = NamesIn(node) };
            Insert(top[0].SpanStart, $"var __pf0=global::PyFlowLens.Rt.Module({file});");
            foreach (var member in top)
            {
                if (Counts(member.Statement))
                    Insert(member.SpanStart, LineCall(LineOf(member.Statement), member.Statement));
                Visit(member.Statement);
            }
            var last = top.Select(m => m.Statement).LastOrDefault(Counts);
            var variables = last == null ? "" : Variables(last, true).TrimStart(',');
            Insert(top[top.Count - 1].Span.End, $"__pf0.Done({variables});__pf0.Exit();");
            scope = null;
        }
        foreach (var member in node.Members.Where(m => !(m is GlobalStatementSyntax))) Visit(member);
    }

    // ---- functions -------------------------------------------------------------

    private static bool Anonymous(ITypeSymbol type) =>
        type.IsAnonymousType || type is IArrayTypeSymbol array && Anonymous(array.ElementType)
        || type is INamedTypeSymbol named && named.TypeArguments.Any(Anonymous);

    private static bool Yields(SyntaxNode body) => body.DescendantNodes(n =>
        !(n is LocalFunctionStatementSyntax || n is AnonymousFunctionExpressionSyntax)).OfType<YieldStatementSyntax>().Any();

    // What a `return` (or `yield return`) in this function hands back.
    private Scope ScopeFor(SyntaxNode node, IMethodSymbol method, bool iterator)
    {
        var inner = new Scope { Frame = "__pf" + ++functions, Node = node, Uses = NamesIn(node) };
        var type = method.ReturnType;
        var named = type as INamedTypeSymbol;
        if (iterator)
        {
            type = named != null && named.TypeArguments.Length == 1 ? named.TypeArguments[0]
                : model.Compilation.GetSpecialType(SpecialType.System_Object);
        }
        else if (method.IsAsync && !method.ReturnsVoid)
        {
            if (named != null && named.TypeArguments.Length == 1) type = named.TypeArguments[0];
            else inner.Void = true;
        }
        inner.Void = inner.Void || method.ReturnsVoid;
        inner.Suspends = iterator || method.IsAsync;
        inner.KeepReturns = method.ReturnsByRef || method.ReturnsByRefReadonly
            || !inner.Void && (type.IsRefLikeType || type.TypeKind == TypeKind.Pointer || type.TypeKind == TypeKind.Error);
        if (!inner.Void && !inner.KeepReturns && !Anonymous(type))
            inner.Returns = type.TypeKind == TypeKind.Dynamic ? "object"
                : type.ToDisplayString(SymbolDisplayFormat.FullyQualifiedFormat);
        return inner;
    }

    private string Enter(Scope inner, IMethodSymbol method, string name, int line)
    {
        var variables = Pairs(method.Parameters.Where(p => p.RefKind != RefKind.Out && Showable(p)));
        var kind = method.MethodKind;
        inner.This = !method.IsStatic && method.ContainingType?.TypeKind == TypeKind.Class
            && kind != MethodKind.AnonymousFunction && kind != MethodKind.LocalFunction;
        if (inner.This) variables += ThisPair;
        return $"var {inner.Frame}=global::PyFlowLens.Rt.Enter({file},{Quote(name)},{line},"
               + $"{(method.IsAsync ? "true" : "false")}{variables});";
    }

    private static string Leave(Scope inner, bool iterator)
    {
        var f = inner.Frame;
        // An iterator may not yield inside a try that has a catch.
        var raise = iterator ? "" : $"catch(global::System.Exception {f}e)when({f}.Raise({f}e)){{throw;}}";
        return $"}}{raise}finally{{{f}.Exit();}}";
    }

    private void BlockBody(SyntaxNode node, IMethodSymbol method, string name, int line, BlockSyntax body)
    {
        bool iterator = Yields(body);
        var inner = ScopeFor(node, method, iterator);
        // A result that cannot be passed along is not shown, rather than shown as nothing.
        var unseen = inner.KeepReturns && !inner.Void ? $"{inner.Frame}.Unseen();" : "";
        Insert(body.OpenBraceToken.Span.End, Enter(inner, method, name, line) + unseen + "try{");
        var outer = scope;
        scope = inner;
        Statements(body.Statements);
        var last = body.Statements.LastOrDefault(Counts);
        var done = last == null || iterator ? "" : $";{inner.Frame}.Done({Variables(last, true).TrimStart(',')});";
        Insert(body.CloseBraceToken.SpanStart, done + Leave(inner, iterator));
        scope = outer;
    }

    // The two halves that turn `expression` into a block that reports itself,
    // or false when this kind of result cannot be passed along.
    private bool ExpressionBody(Scope inner, IMethodSymbol method, string name, int line, ExpressionSyntax value,
        out string opening, out string closing)
    {
        opening = closing = "";
        if (value is RefExpressionSyntax || inner.KeepReturns && !inner.Void) return false;
        bool gives = !inner.Void && !(value is ThrowExpressionSyntax);
        var outer = scope;
        scope = inner;
        opening = "{" + Enter(inner, method, name, line) + "try{" + (gives ? "return " + RetCall(LineOf(value)) : "");
        var parameters = Pairs(method.Parameters.Where(p => p.RefKind != RefKind.Out && Showable(p)));
        closing = (gives ? ")" + parameters + ")" : "") + ";" + Leave(inner, false) + "}";
        scope = outer;
        return true;
    }

    // A member written as `=> expression;`.
    private void Arrow(SyntaxNode node, IMethodSymbol method, string name, int line, ArrowExpressionClauseSyntax arrow,
        SyntaxToken semicolon, bool property = false)
    {
        var inner = ScopeFor(node, method, false);
        if (!ExpressionBody(inner, method, name, line, arrow.Expression, out var opening, out var closing))
        {
            Visit(arrow);
            return;
        }
        Replace(arrow.ArrowToken, (property ? "{get" : "") + opening);
        var outer = scope;
        scope = inner;
        Visit(arrow.Expression);
        scope = outer;
        Replace(semicolon, closing + (property ? "}" : ""));
    }

    // An `extension(...)` block has no name of its own, so look past it.
    private static string TypeName(SyntaxNode node) => node.Ancestors().OfType<BaseTypeDeclarationSyntax>()
        .Select(type => type.Identifier.Text).FirstOrDefault(name => !string.IsNullOrEmpty(name)) ?? "";

    private void Member(BaseMethodDeclarationSyntax node, string name, SyntaxToken at)
    {
        var method = model.GetDeclaredSymbol(node) as IMethodSymbol;
        if (method != null && node.Body != null)
            BlockBody(node, method, TypeName(node) + "." + name, LineOf(at), node.Body);
        else if (method != null && node.ExpressionBody != null)
            Arrow(node, method, TypeName(node) + "." + name, LineOf(at), node.ExpressionBody, node.SemicolonToken);
    }

    public override void VisitMethodDeclaration(MethodDeclarationSyntax node) =>
        Member(node, node.Identifier.Text, node.Identifier);

    public override void VisitConstructorDeclaration(ConstructorDeclarationSyntax node) =>
        Member(node, node.Modifiers.Any(SyntaxKind.StaticKeyword) ? "static constructor" : "constructor", node.Identifier);

    public override void VisitDestructorDeclaration(DestructorDeclarationSyntax node) =>
        Member(node, "destructor", node.Identifier);

    public override void VisitOperatorDeclaration(OperatorDeclarationSyntax node) =>
        Member(node, "operator " + node.OperatorToken.Text, node.OperatorKeyword);

    public override void VisitConversionOperatorDeclaration(ConversionOperatorDeclarationSyntax node) =>
        Member(node, "conversion", node.OperatorKeyword);

    public override void VisitPropertyDeclaration(PropertyDeclarationSyntax node)
    {
        if (node.ExpressionBody != null && model.GetDeclaredSymbol(node) is { GetMethod: { } getter })
            Arrow(node, getter, TypeName(node) + "." + node.Identifier.Text, LineOf(node.Identifier),
                node.ExpressionBody, node.SemicolonToken, true);
        else base.VisitPropertyDeclaration(node);
    }

    public override void VisitIndexerDeclaration(IndexerDeclarationSyntax node)
    {
        if (node.ExpressionBody != null && model.GetDeclaredSymbol(node) is { GetMethod: { } getter })
            Arrow(node, getter, TypeName(node) + ".this[]", LineOf(node.ThisKeyword), node.ExpressionBody,
                node.SemicolonToken, true);
        else base.VisitIndexerDeclaration(node);
    }

    public override void VisitAccessorDeclaration(AccessorDeclarationSyntax node)
    {
        var method = model.GetDeclaredSymbol(node) as IMethodSymbol;
        var owner = node.Parent?.Parent;
        var member = owner is PropertyDeclarationSyntax property ? property.Identifier.Text
            : owner is EventDeclarationSyntax happening ? happening.Identifier.Text : "this[]";
        var name = TypeName(node) + "." + member + (node.Keyword.Text == "get" ? "" : $" ({node.Keyword.Text})");
        if (method != null && node.Body != null) BlockBody(node, method, name, LineOf(node.Keyword), node.Body);
        else if (method != null && node.ExpressionBody != null)
            Arrow(node, method, name, LineOf(node.Keyword), node.ExpressionBody, node.SemicolonToken);
    }

    public override void VisitLocalFunctionStatement(LocalFunctionStatementSyntax node)
    {
        var method = model.GetDeclaredSymbol(node) as IMethodSymbol;
        if (method != null && node.Body != null)
            BlockBody(node, method, node.Identifier.Text, LineOf(node.Identifier), node.Body);
        else if (method != null && node.ExpressionBody != null)
            Arrow(node, method, node.Identifier.Text, LineOf(node.Identifier), node.ExpressionBody, node.SemicolonToken);
    }

    // A callback is named after what it is given to, like `MapGet "/items" callback`.
    private static string CallbackName(SyntaxNode node)
    {
        var parent = node.Parent;
        if (parent is EqualsValueClauseSyntax && parent.Parent is VariableDeclaratorSyntax variable)
            return variable.Identifier.Text;
        if (parent is AssignmentExpressionSyntax assignment)
            return assignment.Left.ToString().Split('\n').Last().Trim();
        if (parent is ArgumentSyntax && parent.Parent is ArgumentListSyntax list
            && list.Parent is InvocationExpressionSyntax call)
        {
            var called = call.Expression is MemberAccessExpressionSyntax access ? access.Name.Identifier.Text
                : call.Expression.ToString();
            var first = list.Arguments[0].Expression as LiteralExpressionSyntax;
            var route = first != null && first.IsKind(SyntaxKind.StringLiteralExpression)
                ? $" \"{first.Token.ValueText}\"" : "";
            return $"{called}{route} callback";
        }
        return "callback";
    }

    private void Lambda(AnonymousFunctionExpressionSyntax node)
    {
        var target = model.GetTypeInfo(node).ConvertedType;
        // An expression tree is data that something like a database query reads: leave it exactly as it is.
        for (var type = target; type != null; type = type.BaseType)
            if (type.Name == "LambdaExpression" && type.ContainingNamespace.ToDisplayString() == "System.Linq.Expressions")
                return;
        var method = model.GetSymbolInfo(node).Symbol as IMethodSymbol;
        if (method == null || target == null || target.TypeKind == TypeKind.Error)
        {
            Visit(node.Body);
            return;
        }
        var name = CallbackName(node);
        if (node.Body is BlockSyntax block)
        {
            BlockBody(node, method, name, LineOf(node), block);
            return;
        }
        var value = (ExpressionSyntax)node.Body;
        var inner = ScopeFor(node, method, false);
        if (!ExpressionBody(inner, method, name, LineOf(node), value, out var opening, out var closing))
        {
            Visit(value);
            return;
        }
        var outer = scope;
        scope = inner;
        bool dynamic = model.GetTypeInfo(value).Type?.TypeKind == TypeKind.Dynamic && inner.Returns != null;
        Insert(value.SpanStart, opening + (dynamic ? $"({inner.Returns})(" : ""));
        Visit(value);
        Insert(value.Span.End, (dynamic ? ")" : "") + closing);
        scope = outer;
    }

    public override void VisitSimpleLambdaExpression(SimpleLambdaExpressionSyntax node) => Lambda(node);
    public override void VisitParenthesizedLambdaExpression(ParenthesizedLambdaExpressionSyntax node) => Lambda(node);
    public override void VisitAnonymousMethodExpression(AnonymousMethodExpressionSyntax node) => Lambda(node);
}
