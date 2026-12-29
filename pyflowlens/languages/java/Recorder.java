// Records a Java program through the JDK's debugging interface (JDI).
// Runs in its own JVM; the program being recorded connects to it.
import com.sun.jdi.*;
import com.sun.jdi.connect.Connector;
import com.sun.jdi.connect.ListeningConnector;
import com.sun.jdi.event.*;
import com.sun.jdi.request.*;

import java.io.IOException;
import java.io.PrintWriter;
import java.math.BigDecimal;
import java.math.BigInteger;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.nio.file.attribute.BasicFileAttributes;
import java.util.*;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

public class Recorder {
    static final int MAX_ITEMS = 25, MAX_STR = 160, MAX_DEPTH = 3, MAX_CHAIN_DEPTH = 14, BUDGET = 300;
    static final Set<String> LINKS = Set.of("next", "prev", "left", "right", "children");
    static final Set<String> SKIPPED = Set.of(".git", "node_modules", "target", "build", "out");
    static final Pattern PACKAGE = Pattern.compile("(?m)^\\s*package\\s+([\\w.]+)\\s*;");
    static final Pattern TYPE_LINE = Pattern.compile(
            "^\\s*(?:(?:public|private|protected|static|final|abstract|sealed)\\s+)*(?:class|record|enum|interface)\\b.*");

    static final Pattern CLOSER = Pattern.compile("^\\s*[}\\])]+[;,)]*\\s*(//.*)?$");

    static final Pattern FOR_EACH = Pattern.compile("^\\s*(\\w+\\s*:\\s*)?for\\s*\\([^;]*:[^;]*\\).*");

    static final class Frame {
        final int id, depth;
        final Method method;
        Frame(int id, Method method, int depth) { this.id = id; this.method = method; this.depth = depth; }
    }

    static Path root;
    static PrintWriter out;
    static int maxSteps, steps, ids;
    static boolean warned;
    static final Map<String, Path> sources = new HashMap<>();           // "com/shop/Cart.java" -> file
    static final Map<ReferenceType, Path> mine = new HashMap<>();
    static final Map<Path, List<String>> texts = new HashMap<>();
    static final Map<Long, List<Frame>> stacks = new HashMap<>();
    static final Map<Long, String> errors = new HashMap<>();

    public static void main(String[] args) throws Exception {
        Path folder = Path.of(args[0]);
        root = Path.of(System.getenv("PYFLOWLENS_ROOT")).toRealPath();
        maxSteps = Integer.parseInt(System.getenv().getOrDefault("PYFLOWLENS_MAX_STEPS", "5000"));
        out = new PrintWriter(Files.newBufferedWriter(folder.resolve("java.ndjson"), StandardCharsets.UTF_8));
        indexSources();

        ListeningConnector connector = Bootstrap.virtualMachineManager().listeningConnectors().stream()
                .filter(c -> c.transport().name().equals("dt_socket")).findFirst().orElseThrow();
        Map<String, Connector.Argument> settings = connector.defaultArguments();
        settings.get("localAddress").setValue("127.0.0.1");
        settings.get("port").setValue("0");
        settings.get("timeout").setValue("60000");
        String address = connector.startListening(settings);
        Path draft = folder.resolve("port.draft");
        Files.writeString(draft, address.substring(address.lastIndexOf(':') + 1));
        Files.move(draft, folder.resolve("port"), StandardCopyOption.ATOMIC_MOVE);
        VirtualMachine vm = connector.accept(settings);
        connector.stopListening(settings);
        try {
            record(vm);
        } catch (VMDisconnectedException ended) {
            // the program finished while we were still asking about it
        } finally {
            closeAll();
            out.close();
        }
    }

    // ---- which classes belong to the project --------------------------------

    static void indexSources() throws IOException {
        Files.walkFileTree(root, new SimpleFileVisitor<Path>() {
            @Override
            public FileVisitResult preVisitDirectory(Path dir, BasicFileAttributes attributes) {
                boolean skip = !dir.equals(root) && SKIPPED.contains(dir.getFileName().toString())
                        && (dir.getParent().equals(root) || Files.exists(dir.resolveSibling("pom.xml"))
                        || Files.exists(dir.resolveSibling("build.gradle")));
                return skip ? FileVisitResult.SKIP_SUBTREE : FileVisitResult.CONTINUE;
            }

            @Override
            public FileVisitResult visitFile(Path file, BasicFileAttributes attributes) throws IOException {
                String name = file.getFileName().toString();
                if (name.endsWith(".java") && attributes.size() < 2_000_000) {
                    Matcher found = PACKAGE.matcher(new String(Files.readAllBytes(file), StandardCharsets.UTF_8));
                    String folder = found.find() ? found.group(1).replace('.', '/') + "/" : "";
                    sources.putIfAbsent(folder + name, file);
                }
                return FileVisitResult.CONTINUE;
            }

            @Override
            public FileVisitResult visitFileFailed(Path file, IOException error) {
                return FileVisitResult.CONTINUE;
            }
        });
    }

    static Path sourceOf(ReferenceType type) {
        try {
            String name = type.name();
            int dot = name.lastIndexOf('.');
            String folder = dot < 0 ? "" : name.substring(0, dot).replace('.', '/') + "/";
            return sources.get(folder + type.sourceName());
        } catch (AbsentInformationException none) {
            return null;
        }
    }

    static String textOf(Path file, int line) {
        List<String> lines = texts.computeIfAbsent(file, path -> {
            try {
                return Files.readAllLines(path, StandardCharsets.UTF_8);
            } catch (IOException unreadable) {
                return List.of();
            }
        });
        return line > 0 && line <= lines.size() ? lines.get(line - 1) : "";
    }

    /** Methods nobody wrote: bridges, and those the compiler files under a class's own line. */
    static boolean generated(Method method, Path file) {
        if (method.isBridge() || (method.isSynthetic() && !method.name().startsWith("lambda$"))) return true;
        try {
            Set<Integer> lines = new HashSet<>();
            for (Location location : method.allLineLocations()) lines.add(location.lineNumber());
            return lines.size() == 1 && TYPE_LINE.matcher(textOf(file, lines.iterator().next())).matches();
        } catch (AbsentInformationException none) {
            return true;
        }
    }

    // ---- the event loop -------------------------------------------------------

    static void watch(VirtualMachine vm, ReferenceType type) {
        Path file = sourceOf(type);
        if (file == null || mine.containsKey(type)) return;
        mine.put(type, file);
        EventRequestManager requests = vm.eventRequestManager();
        boolean any = false;
        for (Method method : type.methods()) {
            if (method.isNative() || method.isAbstract() || generated(method, file)) continue;
            try {
                for (Location location : method.allLineLocations()) {
                    BreakpointRequest point = requests.createBreakpointRequest(location);
                    point.setSuspendPolicy(EventRequest.SUSPEND_EVENT_THREAD);
                    point.enable();
                    any = true;
                }
            } catch (AbsentInformationException none) {
                // compiled without line numbers
            }
        }
        if (any) {
            MethodExitRequest exit = requests.createMethodExitRequest();
            exit.addClassFilter(type);
            exit.setSuspendPolicy(EventRequest.SUSPEND_EVENT_THREAD);
            exit.enable();
        }
    }

    static void record(VirtualMachine vm) throws Exception {
        EventRequestManager requests = vm.eventRequestManager();
        ClassPrepareRequest prepare = requests.createClassPrepareRequest();
        for (String library : new String[] {"java.*", "javax.*", "jdk.*", "sun.*", "com.sun.*"}) {
            prepare.addClassExclusionFilter(library);
        }
        prepare.setSuspendPolicy(EventRequest.SUSPEND_EVENT_THREAD);
        prepare.enable();
        ExceptionRequest thrown = requests.createExceptionRequest(null, true, true);
        thrown.setSuspendPolicy(EventRequest.SUSPEND_EVENT_THREAD);
        thrown.enable();
        boolean full = false;

        while (true) {
            EventSet events = vm.eventQueue().remove();
            for (Event event : events) {
                if (event instanceof VMDisconnectEvent) return;
                try {
                    if (event instanceof VMStartEvent) {
                        for (ReferenceType type : vm.allClasses()) watch(vm, type);
                    } else if (full) {
                        continue;
                    } else if (event instanceof ClassPrepareEvent loaded) {
                        watch(vm, loaded.referenceType());
                    } else if (event instanceof BreakpointEvent stop) {
                        line(stop.thread());
                    } else if (event instanceof MethodExitEvent exit) {
                        left(exit);
                    } else if (event instanceof ExceptionEvent raised) {
                        threw(raised);
                    }
                } catch (VMDisconnectedException ended) {
                    throw ended;
                } catch (Exception problem) {
                    if (!warned) System.err.println("pyflowlens: recording problem: " + problem);
                    warned = true;
                }
            }
            if (!full && steps > maxSteps) {
                full = true;
                requests.deleteAllBreakpoints();
                requests.deleteEventRequests(requests.methodExitRequests());
                requests.deleteEventRequests(requests.exceptionRequests());
                requests.deleteEventRequests(requests.classPrepareRequests());
            }
            events.resume();
        }
    }

    // ---- frames ---------------------------------------------------------------

    static void send(String event) {
        out.println(event);
        out.flush();
    }

    /** Bring our idea of a thread's stack in line with the real one. */
    static List<Frame> sync(ThreadReference thread) throws Exception {
        List<StackFrame> real = thread.frames();
        List<Frame> stack = stacks.computeIfAbsent(thread.uniqueID(), id -> new ArrayList<>());
        List<Integer> ours = new ArrayList<>();                 // indexes, outermost first
        for (int i = real.size() - 1; i >= 0; i--) {
            Location location = real.get(i).location();
            Path file = mine.get(location.declaringType());
            if (file != null && !generated(location.method(), file)) ours.add(i);
        }
        int same = 0;
        while (same < stack.size() && same < ours.size()
                && stack.get(same).method.equals(real.get(ours.get(same)).location().method())
                && stack.get(same).depth == real.size() - ours.get(same)) {
            same++;
        }
        String error = errors.remove(thread.uniqueID());
        while (stack.size() > same) {
            Frame gone = stack.remove(stack.size() - 1);
            send(error == null ? "{\"e\":\"return\",\"id\":" + gone.id + "}"
                    : "{\"e\":\"raise\",\"id\":" + gone.id + ",\"exc\":" + quote(error) + "}");
        }
        for (int position = same; position < ours.size(); position++) {
            int index = ours.get(position);
            StackFrame frame = real.get(index);
            Location location = frame.location();
            Method method = location.method();
            Frame entered = new Frame(++ids, method, real.size() - index);
            send("{\"e\":\"call\",\"id\":" + entered.id
                    + ",\"parent\":" + (stack.isEmpty() ? "null" : stack.get(stack.size() - 1).id)
                    + ",\"file\":" + quote(mine.get(location.declaringType()).toString())
                    + ",\"fn\":" + quote(nameOf(method))
                    + ",\"line\":" + location.lineNumber()
                    + ",\"vars\":" + variables(frame, true) + "}");
            stack.add(entered);
            steps++;
        }
        return stack;
    }

    /** Closing braces, class lines and constructor headers are not steps of their own. */
    static boolean notAStep(Location location) {
        String text = textOf(mine.get(location.declaringType()), location.lineNumber());
        if (CLOSER.matcher(text).matches()) return true;
        if (!location.method().isConstructor()) return false;
        String type = Pattern.quote(simpleName(location.declaringType().name()));
        return TYPE_LINE.matcher(text).matches()
                || text.matches("\\s*(?:(?:public|private|protected)\\s+)?" + type + "\\s*\\(.*");
    }

    /** If this closing brace ends a for-each loop, the line the loop starts on. */
    static int forEachHeader(Path file, int line) {
        int depth = 0;
        for (int n = line; n > 0; n--) {
            String text = textOf(file, n).replaceAll("\"(\\\\.|[^\"\\\\])*\"|'(\\\\.|[^'\\\\])*'|//.*", "");
            for (int i = text.length() - 1; i >= 0; i--) {
                if (text.charAt(i) == '}') depth++;
                else if (text.charAt(i) == '{' && --depth == 0) return FOR_EACH.matcher(text).matches() ? n : 0;
            }
        }
        return 0;
    }

    static void line(ThreadReference thread) throws Exception {
        List<Frame> stack = sync(thread);
        StackFrame top = thread.frame(0);
        if (stack.isEmpty() || !stack.get(stack.size() - 1).method.equals(top.location().method())) return;
        int number = top.location().lineNumber();
        if (notAStep(top.location())) {
            // Java jumps back into a for-each loop from its closing brace: show the loop's line.
            number = forEachHeader(mine.get(top.location().declaringType()), number);
            if (number == 0) return;
        }
        send("{\"e\":\"line\",\"id\":" + stack.get(stack.size() - 1).id
                + ",\"line\":" + number
                + ",\"vars\":" + variables(top, false) + "}");
        steps++;
    }

    static void left(MethodExitEvent exit) throws Exception {
        ThreadReference thread = exit.thread();
        List<Frame> stack = stacks.get(thread.uniqueID());
        if (stack == null || stack.isEmpty()) return;
        Frame frame = stack.get(stack.size() - 1);
        if (!frame.method.equals(exit.method()) || frame.depth != thread.frameCount()) return;
        stack.remove(stack.size() - 1);
        String value = "";
        if (exit.virtualMachine().canGetMethodReturnValues()) {
            Value result = exit.returnValue();
            if (!(result instanceof VoidValue)) value = ",\"value\":" + snap(result, frame.method.name());
        }
        send("{\"e\":\"return\",\"id\":" + frame.id + ",\"vars\":" + variables(thread.frame(0), false)
                + value + "}");
    }

    static void threw(ExceptionEvent event) throws Exception {
        Location from = event.location(), to = event.catchLocation();
        // Exceptions that libraries throw and catch among themselves are their business.
        if (to != null && !mine.containsKey(from.declaringType()) && !mine.containsKey(to.declaringType())) return;
        ThreadReference thread = event.thread();
        List<Frame> stack = sync(thread);
        if (stack.isEmpty()) return;
        String text = simpleName(event.exception().referenceType().name());
        Value message = field(event.exception(), "detailMessage");
        if (message instanceof StringReference string) text += ": " + cut(string.value());
        send("{\"e\":\"error\",\"id\":" + stack.get(stack.size() - 1).id + ",\"exc\":" + quote(text) + "}");
        errors.put(thread.uniqueID(), text);
        if (to == null) {                                   // nothing will catch it
            errors.remove(thread.uniqueID());
            while (!stack.isEmpty()) {
                Frame gone = stack.remove(stack.size() - 1);
                send("{\"e\":\"raise\",\"id\":" + gone.id + ",\"exc\":" + quote(text) + "}");
            }
        }
    }

    static void closeAll() {
        stacks.forEach((thread, stack) -> {
            String error = errors.get(thread);
            while (!stack.isEmpty()) {
                Frame gone = stack.remove(stack.size() - 1);
                send(error == null ? "{\"e\":\"return\",\"id\":" + gone.id + "}"
                        : "{\"e\":\"raise\",\"id\":" + gone.id + ",\"exc\":" + quote(error) + "}");
            }
        });
    }

    static String simpleName(String type) {
        String name = type.substring(type.lastIndexOf('.') + 1);
        String last = name.substring(name.lastIndexOf('$') + 1);
        if (!last.isEmpty() && Character.isDigit(last.charAt(0))) {
            return name.substring(0, name.lastIndexOf('$')).replace('$', '.') + " anonymous";
        }
        return last;
    }

    static String nameOf(Method method) {
        String type = simpleName(method.declaringType().name()), name = method.name();
        if (method.isConstructor()) return "new " + type;
        if (method.isStaticInitializer()) return type + " setup";
        if (name.startsWith("lambda$")) {
            String[] parts = name.split("\\$");
            return (parts.length > 2 && !parts[1].equals("new") ? parts[1] : type) + " lambda";
        }
        return type + "." + name;
    }

    // ---- variables and values -------------------------------------------------

    static String variables(StackFrame frame, boolean argumentsOnly) throws Exception {
        Map<String, Value> seen = new LinkedHashMap<>();
        Method method = frame.location().method();
        ObjectReference self = frame.thisObject();
        if (self != null && !method.isConstructor()) seen.put("this", self);
        try {
            List<LocalVariable> locals = new ArrayList<>(frame.visibleVariables());
            if (argumentsOnly) locals.removeIf(local -> !local.isArgument());
            Map<LocalVariable, Value> values = frame.getValues(locals);
            for (LocalVariable local : locals) seen.put(local.name(), values.get(local));
        } catch (AbsentInformationException none) {
            if (!warned) System.err.println("pyflowlens: compile with `javac -g` to see variables");
            warned = true;
        }
        ReferenceType type = method.declaringType();
        int shown = 0;
        for (com.sun.jdi.Field field : type.fields()) {
            if (field.isStatic() && !field.isFinal() && !field.isSynthetic() && shown++ < 8 && type.isInitialized()) {
                seen.put("global " + field.name(), type.getValue(field));
            }
        }
        StringBuilder json = new StringBuilder("{");
        for (Map.Entry<String, Value> entry : seen.entrySet()) {
            if (json.length() > 1) json.append(',');
            json.append(quote(entry.getKey())).append(':').append(snap(entry.getValue(), entry.getKey()));
        }
        return json.append('}').toString();
    }

    static String snap(Value value, String name) {
        return new Snapper().snap(value, name, 0, new HashSet<>());
    }

    static Value field(ObjectReference object, String name) {
        com.sun.jdi.Field field = object.referenceType().fieldByName(name);
        return field == null ? null : object.getValue(field);
    }

    static int number(ObjectReference object, String name) {
        Value value = field(object, name);
        return value instanceof PrimitiveValue primitive ? primitive.intValue() : 0;
    }

    static String cut(String text) {
        return text.length() > MAX_STR ? text.substring(0, MAX_STR) + "…" : text;
    }

    static String quote(String text) {
        StringBuilder json = new StringBuilder("\"");
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (c == '"' || c == '\\') json.append('\\').append(c);
            else if (c == '\n') json.append("\\n");
            else if (c < 32 || Character.isSurrogate(c)) json.append(String.format("\\u%04x", (int) c));
            else json.append(c);
        }
        return json.append('"').toString();
    }

    static String leaf(String kind, String text) {
        return "{\"k\":\"" + kind + "\",\"v\":" + quote(text) + "}";
    }

    static final class Snapper {
        int budget = BUDGET;

        String snap(Value value, String name, int depth, Set<Long> path) {
            if (value == null) return leaf("none", "null");
            if (--budget < 0) return leaf("more", "…");
            if (value instanceof BooleanValue b) return leaf("bool", String.valueOf(b.value()));
            if (value instanceof CharValue c) return leaf("str", "'" + c.value() + "'");
            if (value instanceof PrimitiveValue) return leaf("num", value.toString());
            if (value instanceof StringReference s) {
                String text = s.value();
                return leaf("str", "\"" + (text.length() > MAX_STR ? text.substring(0, MAX_STR) : text) + "\""
                        + (text.length() > MAX_STR ? "…" : ""));
            }
            ObjectReference object = (ObjectReference) value;
            if (path.contains(object.uniqueID())) return leaf("cycle", "↺ points back");
            Set<Long> deeper = new HashSet<>(path);
            deeper.add(object.uniqueID());
            int limit = LINKS.contains(name) ? MAX_CHAIN_DEPTH : MAX_DEPTH;
            String type = object.referenceType().name();
            if (object instanceof ArrayReference array) {
                int length = array.length();
                if (depth >= limit) return leaf("more", "array of " + length);
                List<Value> items = length == 0 ? List.of() : array.getValues(0, Math.min(length, MAX_ITEMS));
                return sequence("list", length, items, name, depth, deeper);
            }
            if (type.contains("$$Lambda")) return leaf("func", "lambda");
            if (object.referenceType() instanceof ClassType declared && declared.superclass() != null
                    && (declared.isEnum() || declared.superclass().isEnum())) {
                Value constant = field(object, "name");
                if (constant instanceof StringReference s) return leaf("enum", simpleName(type) + "." + s.value());
            }
            if (type.startsWith("java.") || type.startsWith("jdk.") || type.startsWith("javax.")
                    || type.startsWith("sun.")) {
                return library(object, type, name, depth, deeper, limit);
            }
            if (isThrowable(object.referenceType())) {
                Value message = field(object, "detailMessage");
                String text = simpleName(type);
                return leaf("error", message instanceof StringReference s ? text + ": " + cut(s.value()) : text);
            }
            if (depth >= limit) return leaf("more", simpleName(type));
            List<com.sun.jdi.Field> fields = new ArrayList<>(object.referenceType().allFields());
            fields.removeIf(f -> f.isStatic() || f.isSynthetic());
            if (fields.size() > MAX_ITEMS) fields = fields.subList(0, MAX_ITEMS);
            Map<com.sun.jdi.Field, Value> values = object.getValues(fields);
            StringBuilder json = new StringBuilder("{\"k\":\"obj\",\"cls\":" + quote(simpleName(type)) + ",\"a\":[");
            for (int i = 0; i < fields.size(); i++) {
                com.sun.jdi.Field field = fields.get(i);
                if (i > 0) json.append(',');
                json.append('[').append(quote(field.name())).append(',')
                        .append(snap(values.get(field), field.name(), depth + 1, deeper)).append(']');
            }
            return json.append("]}").toString();
        }

        boolean isThrowable(ReferenceType type) {
            for (ClassType k = type instanceof ClassType c ? c : null; k != null; k = k.superclass()) {
                if (k.name().equals("java.lang.Throwable")) return true;
            }
            return false;
        }

        String sequence(String kind, int length, List<Value> items, String name, int depth, Set<Long> path) {
            String inner = LINKS.contains(name) ? name : "";
            StringBuilder json = new StringBuilder("{\"k\":\"" + kind + "\",\"n\":" + length + ",\"i\":[");
            for (int i = 0; i < items.size() && i < MAX_ITEMS; i++) {
                if (i > 0) json.append(',');
                json.append(snap(items.get(i), inner, depth + 1, path));
            }
            return json.append("]}").toString();
        }

        String mapping(String type, int size, List<Value[]> pairs, int depth, Set<Long> path) {
            StringBuilder json = new StringBuilder("{\"k\":\"dict\",\"cls\":" + quote(type) + ",\"n\":" + size + ",\"e\":[");
            for (int i = 0; i < pairs.size(); i++) {
                Value key = pairs.get(i)[0];
                String label = key instanceof StringReference s ? "\"" + cut(s.value()) + "\"" : shortText(key, path);
                if (i > 0) json.append(',');
                json.append('[').append(quote(label)).append(',')
                        .append(snap(pairs.get(i)[1], label, depth + 1, path)).append(']');
            }
            return json.append("]}").toString();
        }

        String shortText(Value key, Set<Long> path) {
            Matcher found = Pattern.compile("\"v\":\"((?:[^\"\\\\]|\\\\.)*)\"").matcher(snap(key, "", 2, path));
            return found.find() ? found.group(1) : "key";
        }

        /** The JDK's own classes: read the common containers from their fields. */
        String library(ObjectReference object, String type, String name, int depth, Set<Long> path, int limit) {
            String simple = simpleName(type);
            switch (type) {
                case "java.lang.Integer", "java.lang.Long", "java.lang.Short", "java.lang.Byte",
                     "java.lang.Double", "java.lang.Float", "java.lang.Boolean", "java.lang.Character",
                     "java.util.concurrent.atomic.AtomicInteger", "java.util.concurrent.atomic.AtomicLong" -> {
                    return snap(field(object, "value"), name, depth, path);
                }
                case "java.util.concurrent.atomic.AtomicReference" -> {
                    return snap(field(object, "value"), name, depth + 1, path);
                }
                case "java.util.Optional" -> {
                    Value held = field(object, "value");
                    return held == null ? leaf("none", "empty") : snap(held, name, depth + 1, path);
                }
                case "java.lang.StringBuilder", "java.lang.StringBuffer" -> {
                    ArrayReference bytes = (ArrayReference) field(object, "value");
                    boolean wide = number(object, "coder") == 1;
                    int count = Math.min(number(object, "count"), MAX_STR);
                    byte[] raw = new byte[count * (wide ? 2 : 1)];
                    for (int i = 0; i < raw.length; i++) raw[i] = ((ByteValue) bytes.getValue(i)).value();
                    return leaf("str", "\"" + new String(raw, wide ? StandardCharsets.UTF_16LE
                            : StandardCharsets.ISO_8859_1) + "\"");
                }
                case "java.math.BigDecimal" -> {
                    PrimitiveValue compact = (PrimitiveValue) field(object, "intCompact");
                    if (compact.longValue() == Long.MIN_VALUE) return leaf("opaque", "BigDecimal");
                    return leaf("num", BigDecimal.valueOf(compact.longValue(), number(object, "scale")).toString());
                }
                case "java.math.BigInteger" -> {
                    if (((ArrayReference) field(object, "mag")).length() > 2) return leaf("opaque", "very large int");
                    BigInteger result = BigInteger.ZERO;
                    for (Value part : ((ArrayReference) field(object, "mag")).getValues()) {
                        long unsigned = Integer.toUnsignedLong(((IntegerValue) part).value());
                        result = result.shiftLeft(32).add(BigInteger.valueOf(unsigned));
                    }
                    return leaf("num", (number(object, "signum") < 0 ? result.negate() : result).toString());
                }
                default -> { }
            }
            for (String wrapped : new String[] {"c", "list", "m"}) {
                if (type.startsWith("java.util.Collections$Unmodifiable") && field(object, wrapped) != null) {
                    return snap(field(object, wrapped), name, depth, path);
                }
            }
            if (depth >= limit) return leaf("more", simple);
            List<Value> items = new ArrayList<>();
            List<Value[]> pairs = new ArrayList<>();
            switch (type) {
                case "java.util.ArrayList", "java.util.PriorityQueue" -> {
                    int size = number(object, "size");
                    ArrayReference data = (ArrayReference) field(object,
                            type.endsWith("Queue") ? "queue" : "elementData");
                    if (size > 0) items = data.getValues(0, Math.min(size, MAX_ITEMS));
                    return sequence("list", size, items, name, depth, path);
                }
                case "java.util.Arrays$ArrayList", "java.util.ImmutableCollections$ListN" -> {
                    ArrayReference data = (ArrayReference) field(object,
                            type.endsWith("ListN") ? "elements" : "a");
                    if (data.length() > 0) items = data.getValues(0, Math.min(data.length(), MAX_ITEMS));
                    return sequence("list", data.length(), items, name, depth, path);
                }
                case "java.util.ImmutableCollections$List12", "java.util.ImmutableCollections$Set12" -> {
                    items.add(field(object, "e0"));
                    Value second = field(object, "e1");
                    boolean absent = second instanceof ObjectReference o
                            && o.referenceType().name().equals("java.lang.Object");
                    if (!absent && second != null) items.add(second);
                    return sequence(type.endsWith("Set12") ? "set" : "list", items.size(), items, name, depth, path);
                }
                case "java.util.ImmutableCollections$SetN" -> {
                    for (Value item : ((ArrayReference) field(object, "elements")).getValues()) {
                        if (item != null && items.size() < MAX_ITEMS) items.add(item);
                    }
                    return sequence("set", number(object, "size"), items, name, depth, path);
                }
                case "java.util.LinkedList" -> {
                    for (ObjectReference node = (ObjectReference) field(object, "first");
                         node != null && items.size() < MAX_ITEMS; node = (ObjectReference) field(node, "next")) {
                        items.add(field(node, "item"));
                    }
                    return sequence("list", number(object, "size"), items, name, depth, path);
                }
                case "java.util.ArrayDeque" -> {
                    ArrayReference data = (ArrayReference) field(object, "elements");
                    int head = number(object, "head"), tail = number(object, "tail");
                    int size = data.length() == 0 ? 0 : Math.floorMod(tail - head, data.length());
                    for (int i = 0; i < size && i < MAX_ITEMS; i++) items.add(data.getValue((head + i) % data.length()));
                    return sequence("list", size, items, name, depth, path);
                }
                case "java.util.HashSet", "java.util.LinkedHashSet", "java.util.TreeSet" -> {
                    ObjectReference map = (ObjectReference) field(object, type.endsWith("TreeSet") ? "m" : "map");
                    entries(map, pairs);
                    for (Value[] pair : pairs) items.add(pair[0]);
                    return sequence("set", number(map, "size"), items, name, depth, path);
                }
                case "java.util.HashMap", "java.util.LinkedHashMap", "java.util.TreeMap" -> {
                    entries(object, pairs);
                    return mapping(simple, number(object, "size"), pairs, depth, path);
                }
                case "java.util.concurrent.ConcurrentHashMap" -> {
                    buckets(object, "val", pairs);
                    return mapping(simple, pairs.size(), pairs, depth, path);
                }
                case "java.util.ImmutableCollections$Map1" -> {
                    pairs.add(new Value[] {field(object, "k0"), field(object, "v0")});
                    return mapping("Map", 1, pairs, depth, path);
                }
                case "java.util.ImmutableCollections$MapN" -> {
                    ArrayReference table = (ArrayReference) field(object, "table");
                    for (int i = 0; i + 1 < table.length() && pairs.size() < MAX_ITEMS; i += 2) {
                        if (table.getValue(i) != null) {
                            pairs.add(new Value[] {table.getValue(i), table.getValue(i + 1)});
                        }
                    }
                    return mapping("Map", number(object, "size"), pairs, depth, path);
                }
                default -> {
                    if (isThrowable(object.referenceType())) {
                        Value message = field(object, "detailMessage");
                        return leaf("error", message instanceof StringReference s
                                ? simple + ": " + cut(s.value()) : simple);
                    }
                    return leaf("opaque", simple);
                }
            }
        }

        void entries(ObjectReference map, List<Value[]> pairs) {
            String type = map.referenceType().name();
            if (type.endsWith("TreeMap")) {
                Deque<ObjectReference> pending = new ArrayDeque<>();
                ObjectReference node = (ObjectReference) field(map, "root");
                while ((node != null || !pending.isEmpty()) && pairs.size() < MAX_ITEMS) {
                    while (node != null) {
                        pending.push(node);
                        node = (ObjectReference) field(node, "left");
                    }
                    node = pending.pop();
                    pairs.add(new Value[] {field(node, "key"), field(node, "value")});
                    node = (ObjectReference) field(node, "right");
                }
            } else if (type.endsWith("LinkedHashMap")) {
                for (ObjectReference node = (ObjectReference) field(map, "head");
                     node != null && pairs.size() < MAX_ITEMS; node = (ObjectReference) field(node, "after")) {
                    pairs.add(new Value[] {field(node, "key"), field(node, "value")});
                }
            } else {
                buckets(map, "value", pairs);
            }
        }

        void buckets(ObjectReference map, String valueName, List<Value[]> pairs) {
            if (!(field(map, "table") instanceof ArrayReference table)) return;
            for (Value bucket : table.getValues()) {
                for (ObjectReference node = (ObjectReference) bucket;
                     node != null && pairs.size() < MAX_ITEMS; node = (ObjectReference) field(node, "next")) {
                    Value key = field(node, "key");
                    if (key != null) pairs.add(new Value[] {key, field(node, valueName)});
                }
            }
        }
    }
}
