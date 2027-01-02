// Added to each project while pyflowlens records it. The rewritten code calls it
// to report functions, lines and variables. Kept to old C# so that any project
// can compile it, and it never calls the program's own methods or properties.
#pragma warning disable
namespace PyFlowLens
{
    using SBuilder = global::System.Text.StringBuilder;
    using SInvariant = global::System.Globalization.CultureInfo;

    internal sealed class Rt
    {
        private static readonly Rt Silent = new Rt();
        private static readonly object[] Shared = Setup();

        private string id, parent, request, value, error;
        private object[] final;
        private bool done;

        // ---- state shared by every assembly of the program -----------------

        private static object Gate { get { return Shared[0]; } }
        private static global::System.Threading.AsyncLocal<string> Current
        { get { return (global::System.Threading.AsyncLocal<string>)Shared[1]; } }
        private static global::System.Threading.AsyncLocal<string> Request
        { get { return (global::System.Threading.AsyncLocal<string>)Shared[2]; } }
        private static global::System.IO.TextWriter Output
        { get { return (global::System.IO.TextWriter)Shared[3]; } }
        private static long[] Ids { get { return (long[])Shared[4]; } }
        private static global::System.Collections.Generic.Dictionary<string, int> Counts
        { get { return (global::System.Collections.Generic.Dictionary<string, int>)Shared[5]; } }
        private static global::System.Collections.Generic.HashSet<global::System.Reflection.Assembly> Ours
        { get { return (global::System.Collections.Generic.HashSet<global::System.Reflection.Assembly>)Shared[6]; } }
        // The frames still running: id -> how to end it with an error, and its parent's id.
        private static global::System.Collections.Generic.Dictionary<string, object[]> Open
        { get { return (global::System.Collections.Generic.Dictionary<string, object[]>)Shared[8]; } }

        private static object[] Setup()
        {
            try
            {
                string folder = global::System.Environment.GetEnvironmentVariable("PYFLOWLENS_EVENTS");
                if (string.IsNullOrEmpty(folder)) return null;
                var domain = global::System.AppDomain.CurrentDomain;
                lock (domain)
                {
                    var state = domain.GetData("pyflowlens") as object[];
                    if (state == null)
                    {
                        int pid = global::System.Diagnostics.Process.GetCurrentProcess().Id;
                        var file = new global::System.IO.FileStream(
                            global::System.IO.Path.Combine(folder, "cs-" + pid + ".ndjson"),
                            global::System.IO.FileMode.Append, global::System.IO.FileAccess.Write,
                            global::System.IO.FileShare.ReadWrite);
                        var writer = new global::System.IO.StreamWriter(file, new global::System.Text.UTF8Encoding(false));
                        writer.AutoFlush = true;
                        int most;
                        if (!int.TryParse(global::System.Environment.GetEnvironmentVariable("PYFLOWLENS_MAX_STEPS"), out most))
                            most = 4000;
                        state = new object[] {
                            new object(), new global::System.Threading.AsyncLocal<string>(),
                            new global::System.Threading.AsyncLocal<string>(), writer, new long[] { 0, pid, most },
                            new global::System.Collections.Generic.Dictionary<string, int>(),
                            new global::System.Collections.Generic.HashSet<global::System.Reflection.Assembly>(),
                            new bool[1], new global::System.Collections.Generic.Dictionary<string, object[]>() };
                        domain.SetData("pyflowlens", state);
                        var shared = state;
                        domain.UnhandledException += delegate(object sender, global::System.UnhandledExceptionEventArgs e)
                        {
                            Crashed(shared, e.ExceptionObject as global::System.Exception);
                        };
                    }
                    ((global::System.Collections.Generic.HashSet<global::System.Reflection.Assembly>)state[6])
                        .Add(typeof(Rt).Assembly);
#if NETCOREAPP3_0_OR_GREATER
                    var listening = (bool[])state[7];
                    if (!listening[0])
                    {
                        listening[0] = true;
                        global::System.Diagnostics.DiagnosticListener.AllListeners.Subscribe(new Listeners(state));
                    }
#endif
                    return state;
                }
            }
            catch (global::System.Exception problem)
            {
                global::System.Console.Error.WriteLine("pyflowlens: recording problem: " + problem.Message);
                return null;
            }
        }

        // Nothing catches it, so the program is about to stop. Not every platform runs
        // `finally` blocks then, and top-level statements have none.
        private static void Crashed(object[] state, global::System.Exception problem)
        {
            if (problem == null) return;
            try
            {
                var open = (global::System.Collections.Generic.Dictionary<string, object[]>)state[8];
                string id = ((global::System.Threading.AsyncLocal<string>)state[1]).Value;
                object[] found;
                while (id != null)
                {
                    lock (state[0]) if (!open.TryGetValue(id, out found)) return;
                    ((global::System.Action<global::System.Exception>)found[0])(problem);
                    id = (string)found[1];
                }
            }
            catch (global::System.Exception) { }
        }

        private void Fail(global::System.Exception problem)
        {
            Raise(problem);
            Exit();
        }

#if NETCOREAPP3_0_OR_GREATER
        // ---- web requests, as ASP.NET Core announces them ------------------

        private sealed class Listeners : global::System.IObserver<global::System.Diagnostics.DiagnosticListener>
        {
            private readonly object[] state;
            public Listeners(object[] shared) { state = shared; }
            public void OnCompleted() { }
            public void OnError(global::System.Exception error) { }
            public void OnNext(global::System.Diagnostics.DiagnosticListener listener)
            {
                if (listener.Name != "Microsoft.AspNetCore") return;
                listener.Subscribe(new Requests(state), delegate(string name, object a, object b)
                {
                    return name.StartsWith("Microsoft.AspNetCore.Hosting.HttpRequestIn");
                });
            }
        }

        private sealed class Requests : global::System.IObserver<
            global::System.Collections.Generic.KeyValuePair<string, object>>
        {
            private readonly object[] state;
            public Requests(object[] shared) { state = shared; }
            public void OnCompleted() { }
            public void OnError(global::System.Exception error) { }
            public void OnNext(global::System.Collections.Generic.KeyValuePair<string, object> heard)
            {
                bool start = heard.Key.EndsWith(".Start");
                if (!start && !heard.Key.EndsWith(".Stop")) return;
                try
                {
                    object context = heard.Value;
                    if (Read(context, "Request") == null) context = Read(context, "HttpContext");
                    var items = Read(context, "Items") as
                        global::System.Collections.Generic.IDictionary<object, object>;
                    if (items == null) return;
                    var requests = (global::System.Threading.AsyncLocal<string>)state[2];
                    var ids = (long[])state[4];
                    var b = new SBuilder();
                    if (start)
                    {
                        string tr = "r" + ids[1] + ":" + global::System.Threading.Interlocked.Increment(ref ids[0]);
                        items["pyflowlens"] = tr;
                        requests.Value = tr;
                        ((global::System.Threading.AsyncLocal<string>)state[1]).Value = null;
                        object request = Read(context, "Request");
                        string query = Text(Read(request, "QueryString"));
                        b.Append("{\"e\":\"request\",\"tr\":"); Quote(b, tr);
                        b.Append(",\"method\":"); Quote(b, Text(Read(request, "Method")));
                        b.Append(",\"path\":"); Quote(b, Text(Read(request, "PathBase")) + Text(Read(request, "Path")));
                        b.Append(",\"query\":"); Quote(b, query.StartsWith("?") ? query.Substring(1) : query);
                    }
                    else
                    {
                        object tr;
                        if (!items.TryGetValue("pyflowlens", out tr)) return;
                        b.Append("{\"e\":\"done\",\"tr\":"); Quote(b, (string)tr);
                        b.Append(",\"status\":").Append(Text(Read(Read(context, "Response"), "StatusCode")));
                    }
                    Send(state, b.Append('}'));
                }
                catch (global::System.Exception) { }
            }

            // A property of one of ASP.NET's own objects.
            private static object Read(object from, string name)
            {
                if (from == null) return null;
                for (var type = from.GetType(); type != null; type = type.BaseType)
                {
                    var found = type.GetProperty(name, global::System.Reflection.BindingFlags.Instance
                        | global::System.Reflection.BindingFlags.Public
                        | global::System.Reflection.BindingFlags.DeclaredOnly);
                    if (found != null) return found.GetValue(from, null);
                }
                return null;
            }

            private static string Text(object value) { return value == null ? "" : value.ToString(); }
        }
#endif

        // ---- what the rewritten code calls ---------------------------------

        internal static Rt Enter(string file, string name, int line, bool isAsync, params object[] vars)
        {
            return Start(file, name, line, isAsync, false, vars);
        }

        internal static Rt Module(string file) { return Start(file, "", 1, false, true, null); }

        private static Rt Start(string file, string name, int line, bool isAsync, bool module, object[] vars)
        {
            if (Shared == null) return Silent;
            try
            {
                string tr = Request.Value;
                if (!Count(tr)) return Silent;
                var frame = new Rt();
                frame.id = Ids[1] + ":" + global::System.Threading.Interlocked.Increment(ref Ids[0]);
                frame.parent = Current.Value;
                frame.request = tr;
                Current.Value = frame.id;
                lock (Gate) Open[frame.id] = new object[] {
                    new global::System.Action<global::System.Exception>(frame.Fail), frame.parent };
                var b = frame.Begin("call");
                if (frame.parent != null) { b.Append(",\"parent\":"); Quote(b, frame.parent); }
                if (tr != null) { b.Append(",\"tr\":"); Quote(b, tr); }
                b.Append(",\"file\":"); Quote(b, file);
                b.Append(",\"fn\":"); Quote(b, name);
                b.Append(",\"line\":").Append(line);
                if (!module) b.Append(",\"def\":").Append(line);
                b.Append(",\"async\":").Append(isAsync ? "true" : "false");
                b.Append(",\"module\":").Append(module ? "true" : "false");
                Variables(b, vars);
                Send(Shared, b.Append('}'));
                return frame;
            }
            catch (global::System.Exception) { return Silent; }
        }

        internal void Line(int line, params object[] vars)
        {
            if (id == null) return;
            try
            {
                if (!Count(request)) return;
                var b = Begin("line");
                b.Append(",\"line\":").Append(line);
                Variables(b, vars);
                Send(Shared, b.Append('}'));
            }
            catch (global::System.Exception) { }
        }

        internal T Ret<T>(int line, T result, params object[] vars)
        {
            if (id != null)
            {
                try
                {
                    var b = new SBuilder();
                    Value(b, result);
                    value = b.ToString();
                    final = vars;
                }
                catch (global::System.Exception) { }
            }
            return result;
        }

        // `return` among top-level statements, which have no `finally` around them.
        internal T Quit<T>(int line, T result, params object[] vars)
        {
            Ret(line, result, vars);
            Exit();
            return result;
        }

        internal void Done(params object[] vars) { final = vars; }

        internal void Unseen() { value = "{\"k\":\"opaque\",\"v\":\"not shown\"}"; }

        internal bool Raise(global::System.Exception problem)
        {
            if (id != null) error = problem.GetType().Name + ": " + Short(Message(problem));
            return false;      // only looking: the exception carries on as it was
        }

        internal void Exit()
        {
            if (id == null || done) return;
            done = true;
            try
            {
                lock (Gate) Open.Remove(id);
                Current.Value = parent;
                var b = Begin(error == null ? "return" : "raise");
                if (error != null) { b.Append(",\"exc\":"); Quote(b, error); }
                else
                {
                    b.Append(",\"value\":").Append(value ?? "{\"k\":\"none\",\"v\":\"nothing\"}");
                    if (final != null) Variables(b, final);
                }
                Send(Shared, b.Append('}'));
            }
            catch (global::System.Exception) { }
        }

        internal T Pause<T>(int line, T awaited)
        {
            Suspend(line, "await");
            return awaited;
        }

        internal T Resume<T>(T result)
        {
            Resume();
            return result;
        }

        internal void Resume()
        {
            if (id == null || done) return;
            try
            {
                Current.Value = id;
                Send(Shared, Begin("resume").Append('}'));
            }
            catch (global::System.Exception) { }
        }

        internal T Yield<T>(int line, T item)
        {
            Suspend(line, "yield");
            if (id != null && Shared != null) Current.Value = parent;
            return item;
        }

        private void Suspend(int line, string why)
        {
            if (id == null) return;
            try
            {
                var b = Begin("suspend");
                b.Append(",\"line\":").Append(line).Append(",\"why\":"); Quote(b, why);
                Send(Shared, b.Append('}'));
            }
            catch (global::System.Exception) { }
        }

        // ---- writing events ------------------------------------------------

        private static bool Count(string tr)
        {
            lock (Gate)
            {
                int n;
                Counts.TryGetValue(tr ?? "", out n);
                Counts[tr ?? ""] = n + 1;
                return n <= Ids[2];
            }
        }

        private SBuilder Begin(string kind)
        {
            var b = new SBuilder("{\"e\":\"").Append(kind).Append("\",\"id\":");
            Quote(b, id);
            return b;
        }

        private static void Send(object[] state, SBuilder line)
        {
            lock (state[0]) ((global::System.IO.TextWriter)state[3]).Write(line.Append('\n').ToString());
        }

        private static void Quote(SBuilder b, string text)
        {
            b.Append('"');
            foreach (char c in text)
            {
                if (c == '"' || c == '\\') b.Append('\\').Append(c);
                else if (c == '\n') b.Append("\\n");
                else if (c == '\t') b.Append("\\t");
                else if (c == '\r') b.Append("\\r");
                else if (c < ' ' || (c >= '\uD800' && c <= '\uDFFF')) b.Append("\\u").Append(((int)c).ToString("x4"));
                else b.Append(c);
            }
            b.Append('"');
        }

        private static string Short(string text)
        {
            return text.Length <= 160 ? text : text.Substring(0, 160) + "…";
        }

        // ---- reading values ------------------------------------------------

        // `vars` is name, value, name, value ...
        private static void Variables(SBuilder b, object[] vars)
        {
            b.Append(",\"vars\":{");
            int budget = 600;
            for (int i = 0; vars != null && i + 1 < vars.Length; i += 2)
            {
                if (i > 0) b.Append(',');
                var name = (string)vars[i];
                Quote(b, name);
                b.Append(':');
                int mark = b.Length;
                try { Snap(b, vars[i + 1], name, 0, new global::System.Collections.Generic.List<object>(), ref budget); }
                catch (global::System.Exception)
                {
                    b.Length = mark;
                    Leaf(b, "opaque", "could not be read");
                }
            }
            b.Append('}');
        }

        private static void Value(SBuilder b, object value)
        {
            int budget = 300;
            Snap(b, value, "", 0, new global::System.Collections.Generic.List<object>(), ref budget);
        }

        private static void Leaf(SBuilder b, string kind, string text)
        {
            b.Append("{\"k\":\"").Append(kind).Append("\",\"v\":");
            Quote(b, text);
            b.Append('}');
        }

        private static bool FromDotNet(global::System.Type type)
        {
            string name = type.Assembly.GetName().Name;
            return name == "mscorlib" || name == "netstandard" || name == "System" || name.StartsWith("System.");
        }

        private static string NameOf(global::System.Type type)
        {
            if (type.IsArray) return NameOf(type.GetElementType()) + "[]";
            string name = type.Name;
            int tick = name.IndexOf('`');
            if (name.Contains("AnonymousType")) return "object";
            if (tick < 0) return name;
            var inner = new global::System.Collections.Generic.List<string>();
            foreach (var argument in type.GetGenericArguments()) inner.Add(NameOf(argument));
            return name.Substring(0, tick) + "<" + string.Join(", ", inner.ToArray()) + ">";
        }

        private static string Message(global::System.Exception problem)
        {
            // The field, not the property: a program's own exception can override that.
            var field = typeof(global::System.Exception).GetField("_message",
                global::System.Reflection.BindingFlags.Instance | global::System.Reflection.BindingFlags.NonPublic);
            var found = field == null ? null : field.GetValue(problem) as string;
            if (found != null) return found;
            return Ours.Contains(problem.GetType().Assembly) ? "" : problem.Message;
        }

        private static void Snap(SBuilder b, object value, string name, int depth,
            global::System.Collections.Generic.List<object> seen, ref int budget)
        {
            if (value == null) { Leaf(b, "none", "null"); return; }
            var type = value.GetType();
            if (value is bool) { Leaf(b, "bool", (bool)value ? "true" : "false"); return; }
            if (type.IsEnum) { Leaf(b, "value", type.Name + "." + value); return; }
            if (value is string)
            {
                var text = (string)value;
                var quoted = new SBuilder();
                Quote(quoted, text.Length <= 160 ? text : text.Substring(0, 160));
                Leaf(b, "str", quoted + (text.Length > 160 ? "…" : ""));
                return;
            }
            if (value is char) { Leaf(b, "str", "'" + value + "'"); return; }
            if (type.IsPrimitive || value is decimal || type.FullName == "System.Numerics.BigInteger")
            {
                var number = value as global::System.IFormattable;
                Leaf(b, "num", Short(number != null ? number.ToString(null, SInvariant.InvariantCulture)
                    : value.ToString()));
                return;
            }
            bool ours = Ours.Contains(type.Assembly);
            if (!ours && FromDotNet(type) && (value is global::System.IFormattable && type.IsValueType
                || value is global::System.Uri || value is global::System.Version))
            {
                var formatted = value as global::System.IFormattable;
                Leaf(b, "value", Short(formatted != null ? formatted.ToString(null, SInvariant.InvariantCulture)
                    : value.ToString()));
                return;
            }
            var made = value as global::System.Delegate;
            if (made != null) { Leaf(b, "func", "function"); return; }
            var problem = value as global::System.Exception;
            if (problem != null) { Leaf(b, "error", type.Name + ": " + Short(Message(problem))); return; }
            if (value is global::System.Threading.Tasks.Task) { Leaf(b, "opaque", "Task"); return; }
            if (type.FullName == "System.Text.Json.JsonElement") { Leaf(b, "value", Short(value.ToString())); return; }
            if (--budget < 0) { Leaf(b, "more", "…"); return; }

            if (!type.IsValueType)
                foreach (var above in seen)
                    if (object.ReferenceEquals(above, value)) { Leaf(b, "cycle", "↺ points back"); return; }
            string lower = name.ToLowerInvariant();
            bool link = lower == "next" || lower == "prev" || lower == "left" || lower == "right" || lower == "children";
            int deepest = link ? 14 : 3;
            seen.Add(value);
            try
            {
                var array = value as global::System.Array;
                if (array != null && array.Rank != 1) { Leaf(b, "opaque", NameOf(type)); return; }
                bool tuple = !ours && (type.FullName.StartsWith("System.ValueTuple`")
                    || type.FullName.StartsWith("System.Tuple`"));
                bool pair = !ours && type.FullName.StartsWith("System.Collections.Generic.KeyValuePair`");
                var dictionary = value as global::System.Collections.IDictionary;
                var many = value as global::System.Collections.ICollection;
                bool set = false, counted = false;
                if (!ours && FromDotNet(type) && !type.IsArray)
                    foreach (var kind in type.GetInterfaces())
                    {
                        if (!kind.IsGenericType) continue;
                        var shape = kind.GetGenericTypeDefinition().Name;
                        if (shape == "ISet`1" || shape == "IReadOnlySet`1") set = true;
                        if (shape == "ICollection`1" || shape == "IReadOnlyCollection`1") counted = true;
                    }
                if (tuple || pair)
                {
                    var parts = new global::System.Collections.Generic.List<object>();
                    if (pair)
                    {
                        parts.Add(type.GetProperty("Key").GetValue(value, null));
                        parts.Add(type.GetProperty("Value").GetValue(value, null));
                    }
                    else if (type.IsValueType)
                        foreach (var field in type.GetFields()) parts.Add(field.GetValue(value));
                    else
                        foreach (var property in type.GetProperties()) parts.Add(property.GetValue(value, null));
                    Items(b, "list", parts, parts.Count, "", depth, seen, ref budget);
                }
                else if (!ours && dictionary != null && FromDotNet(type))
                {
                    if (depth >= deepest) { Leaf(b, "more", "dictionary of " + dictionary.Count); return; }
                    b.Append("{\"k\":\"dict\",\"n\":").Append(dictionary.Count).Append(",\"e\":[");
                    int i = 0;
                    var entries = dictionary.GetEnumerator();
                    while (i < 25 && entries.MoveNext())
                    {
                        if (i++ > 0) b.Append(',');
                        var key = entries.Key;
                        string label = key is string ? (string)key
                            : key != null && (key.GetType().IsPrimitive || key.GetType().IsEnum) ? key.ToString()
                            : key == null ? "null" : NameOf(key.GetType());
                        b.Append('[');
                        Quote(b, Short(label));
                        b.Append(',');
                        Snap(b, entries.Value, label, depth + 1, seen, ref budget);
                        b.Append(']');
                    }
                    b.Append("]}");
                }
                // Only .NET's own collections are walked: walking another could run a query.
                else if (!ours && (array != null || (FromDotNet(type) && (many != null || set || counted))))
                {
                    int total = many != null ? many.Count : -1;
                    var source = (global::System.Collections.IEnumerable)value;
                    if (total < 0)
                    {
                        total = 0;
                        foreach (var item in source) total++;
                    }
                    if (depth >= deepest) { Leaf(b, "more", "list of " + total); return; }
                    Items(b, set ? "set" : "list", source, total, link ? name : "", depth, seen, ref budget);
                }
                else if (ours)
                {
                    if (depth >= deepest) { Leaf(b, "more", NameOf(type)); return; }
                    Fields(b, value, type, depth, seen, ref budget);
                }
                else if (!Response(b, value, type, depth, seen, ref budget)) Leaf(b, "opaque", NameOf(type));
            }
            finally { seen.RemoveAt(seen.Count - 1); }
        }

        private static void Items(SBuilder b, string kind, global::System.Collections.IEnumerable source, int total,
            string name, int depth, global::System.Collections.Generic.List<object> seen, ref int budget)
        {
            b.Append("{\"k\":\"").Append(kind).Append("\",\"n\":").Append(total).Append(",\"i\":[");
            int i = 0;
            foreach (var item in source)
            {
                if (i == 25) break;
                if (i++ > 0) b.Append(',');
                Snap(b, item, name, depth + 1, seen, ref budget);
            }
            b.Append("]}");
        }

        // What an ASP.NET handler answers with, such as Ok(x) or NotFound().
        private static bool Response(SBuilder b, object value, global::System.Type type, int depth,
            global::System.Collections.Generic.List<object> seen, ref int budget)
        {
            if (depth >= 3 || !type.Assembly.GetName().Name.StartsWith("Microsoft.AspNetCore")) return false;
            var status = type.GetProperty("StatusCode", typeof(int?)) ?? type.GetProperty("StatusCode", typeof(int));
            var body = type.GetProperty("Value");
            if (status == null && body == null) return false;
            b.Append("{\"k\":\"obj\",\"cls\":");
            Quote(b, NameOf(type));
            b.Append(",\"a\":[");
            if (status != null)
            {
                b.Append("[\"status\",");
                Snap(b, status.GetValue(value, null), "status", depth + 1, seen, ref budget);
                b.Append(']');
            }
            if (body != null)
            {
                if (status != null) b.Append(',');
                b.Append("[\"value\",");
                Snap(b, body.GetValue(value, null), "value", depth + 1, seen, ref budget);
                b.Append(']');
            }
            b.Append("]}");
            return true;
        }

        // The program's own objects are shown by their fields, which runs none of its code.
        private static void Fields(SBuilder b, object value, global::System.Type type, int depth,
            global::System.Collections.Generic.List<object> seen, ref int budget)
        {
            b.Append("{\"k\":\"obj\",\"cls\":");
            Quote(b, NameOf(type));
            b.Append(",\"a\":[");
            int shown = 0;
            for (var level = type; level != null && Ours.Contains(level.Assembly); level = level.BaseType)
            {
                foreach (var field in level.GetFields(global::System.Reflection.BindingFlags.Instance
                    | global::System.Reflection.BindingFlags.Public | global::System.Reflection.BindingFlags.NonPublic
                    | global::System.Reflection.BindingFlags.DeclaredOnly))
                {
                    string name = field.Name;
                    if (name.StartsWith("<"))
                    {
                        // <Price>k__BackingField is a property; <Name>i__Field is an anonymous object's.
                        if (!name.EndsWith(">k__BackingField") && !name.EndsWith(">i__Field")) continue;
                        name = name.Substring(1, name.IndexOf('>') - 1);
                    }
                    if (shown == 25) break;
                    if (shown++ > 0) b.Append(',');
                    b.Append('[');
                    Quote(b, name);
                    b.Append(',');
                    Snap(b, field.GetValue(value), name, depth + 1, seen, ref budget);
                    b.Append(']');
                }
            }
            b.Append("]}");
        }
    }
}
