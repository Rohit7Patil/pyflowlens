# frozen_string_literal: false
# Loaded into a Ruby program through RUBYOPT: reports calls, lines and variables.
# Values are read with the built-in methods of Object, Array, Hash and String,
# so a program's own inspect, to_s or each are never run.
require "json"

module PyflowlensRecorder
  ROOT = File.realpath(ENV.fetch("PYFLOWLENS_ROOT", Dir.pwd))
  MAX_STEPS = Integer(ENV.fetch("PYFLOWLENS_MAX_STEPS", "4000"))
  OUTPUT = File.open(File.join(ENV.fetch("PYFLOWLENS_EVENTS"), "ruby-#{Process.pid}.ndjson"), "a")
  OUTPUT.sync = true
  CLASS_OF = Kernel.instance_method(:class)
  IVARS = Kernel.instance_method(:instance_variables)
  IVAR = Kernel.instance_method(:instance_variable_get)
  LINKS = %w[next prev left right children].freeze
  Frame = Struct.new(:id, :path, :module_level, :error, :shown)
  Fresh = Struct.new(:shown)

  @ids = 0
  @count = 0
  @files = {}
  @lock = Mutex.new

  class << self
    def recorded(path)
      @files.fetch(path) do
        full = path && !path.start_with?("<", "(") && File.exist?(path) && File.realpath(path)
        inside = full && full.start_with?(ROOT + File::SEPARATOR) && full != __FILE__ &&
                 !full.delete_prefix(ROOT).match?(%r{/(vendor|node_modules|\.[^/]+)/})
        @files[path] = inside ? full : nil
      end
    end

    def send_event(event)
      @lock.synchronize { OUTPUT.write(JSON.generate(event) << "\n") }
    rescue IOError, SystemCallError, JSON::GeneratorError
      nil
    end

    def text(string, limit = 160)
      piece = string.byteslice(0, limit * 2).to_s.scrub[0, limit]
      piece.inspect.encode("UTF-8", invalid: :replace, undef: :replace) + (string.bytesize > limit ? "…" : "")
    end

    def project_class?(type)
      name = Module.instance_method(:name).bind_call(type)
      return false unless name
      source = Object.const_source_location(name)
      !!(source && source.first && recorded(source.first))
    rescue NameError
      false
    end

    def snap(value, name = "", depth = 0, seen = {}, budget = [300])
      case value
      when nil then return { k: "none", v: "nil" }
      when true, false then return { k: "bool", v: value.to_s }
      when Integer then return { k: "num", v: value.bit_length < 512 ? value.to_s : "very large int" }
      when Float then return { k: "num", v: value.to_s }
      when String then return { k: "str", v: text(value) }
      when Symbol then return { k: "value", v: ":#{value}" }
      when Proc, Method then return { k: "func", v: "block" }
      when Module then return { k: "func", v: Module.instance_method(:name).bind_call(value) || "class" }
      when Exception then return { k: "error", v: CLASS_OF.bind_call(value).to_s }
      end
      budget[0] -= 1
      return { k: "more", v: "…" } if budget[0] < 0
      return { k: "cycle", v: "↺ points back" } if seen[value.__id__]

      type = CLASS_OF.bind_call(value)
      deepest = LINKS.include?(name) ? 14 : 3
      seen[value.__id__] = true
      begin
        case value
        when Array
          size = Array.instance_method(:length).bind_call(value)
          return { k: "more", v: "list of #{size}" } if depth >= deepest
          items = Array.instance_method(:first).bind_call(value, 25)
          inner = LINKS.include?(name) ? name : ""
          { k: "list", n: size, i: items.map { |x| snap(x, inner, depth + 1, seen, budget) } }
        when Hash
          size = Hash.instance_method(:size).bind_call(value)
          return { k: "more", v: "hash of #{size}" } if depth >= 3
          entries = []
          Hash.instance_method(:each_pair).bind_call(value) do |key, item|
            break if entries.length >= 25
            label = snap(key, "", depth + 1, seen, budget)[:v] || "key"
            secret = key.is_a?(String) || key.is_a?(Symbol) ? key.to_s : ""
            entries << [label, snap(item, secret, depth + 1, seen, budget)]
          end
          { k: "dict", n: size, e: entries }
        else
          return { k: "opaque", v: type.to_s } unless value.is_a?(Struct) || project_class?(type)
          return { k: "more", v: type.to_s } if depth >= deepest
          pairs =
            if value.is_a?(Struct)
              Struct.instance_method(:members).bind_call(value).zip(Struct.instance_method(:to_a).bind_call(value))
            else
              IVARS.bind_call(value).map { |n| [n.to_s.delete_prefix("@"), IVAR.bind_call(value, n)] }
            end
          { k: "obj", cls: type.to_s,
            a: pairs.first(25).map { |key, item| [key.to_s, snap(item, key.to_s, depth + 1, seen, budget)] } }
        end
      ensure
        seen.delete(value.__id__)
      end
    end

    # Ruby knows a scope's variables before they are assigned (they read as nil),
    # so a variable appears once it has held something.
    def variables(frame, binding, receiver)
      out = {}
      binding.local_variables.each do |name|
        value = binding.local_variable_get(name)
        next if value.nil? && !frame.shown[name]
        frame.shown[name] = true
        out[name.to_s] = snap(value, name.to_s)
      end
      out["self"] = snap(receiver) if receiver && project_class?(CLASS_OF.bind_call(receiver))
      out
    end

    def stack
      Thread.current[:pyflowlens_stack] ||= []
    end

    def open_frame(path, fn, line, vars, module_level, shown = {})
      @count += 1
      frame = Frame.new((@ids += 1), path, module_level, nil, shown)
      send_event(e: "call", id: frame.id, parent: stack.last&.id, file: path, fn: fn,
                 def: module_level ? nil : line, line: line, module: module_level, vars: vars)
      stack.push(frame)
      frame
    end

    def close_frame(frame, value = nil)
      if frame.error
        send_event(e: "raise", id: frame.id, exc: frame.error)
      else
        send_event(e: "return", id: frame.id, value: value)
      end
    end

    def method_name(trace)
      owner = trace.defined_class
      if owner.singleton_class?
        subject = trace.self
        subject.is_a?(Module) ? "#{subject}.#{trace.method_id}" : trace.method_id.to_s
      else
        owner == Object ? trace.method_id.to_s : "#{owner}##{trace.method_id}"
      end
    end

    def handle(trace)
      path = recorded(trace.path)
      return unless path && @count <= MAX_STEPS
      frames = stack
      case trace.event
      when :call
        fresh = Fresh.new({})
        vars = variables(fresh, trace.binding, nil)
        open_frame(path, method_name(trace), trace.lineno, vars, false, fresh.shown)
      when :line
        @count += 1
        # Leaving a required file ends its top-level frame.
        while frames.last && frames.last.path != path && frames.last.module_level &&
              frames.any? { |f| f.path == path }
          close_frame(frames.pop)
        end
        frame = frames.reverse_each.find { |f| f.path == path }
        frame ||= open_frame(path, "main", trace.lineno, {}, true)
        frame.error = nil
        send_event(e: "line", id: frame.id, line: trace.lineno,
                   vars: variables(frame, trace.binding, frame.module_level ? nil : trace.self))
      when :return
        frame = frames.last
        if frame && frame.path == path
          # `initialize` gives back whatever its last line was, which nobody receives.
          result = trace.method_id == :initialize ? { k: "none", v: "nothing" } : snap(trace.return_value, trace.method_id.to_s)
          close_frame(frames.pop, result)
        end
      when :b_call
        # A block run from another file gets its own frame; otherwise it is part of the method around it.
        opened = frames.last && frames.last.path != path
        open_frame(path, "block", trace.lineno, {}, false) if opened
        (Thread.current[:pyflowlens_blocks] ||= []).push(opened)
      when :b_return
        close_frame(frames.pop, snap(trace.return_value)) if Thread.current[:pyflowlens_blocks]&.pop && frames.last
      when :raise
        error = trace.raised_exception
        message = Exception.instance_method(:message).bind_call(error).to_s[0, 160]
        frames.last.error = "#{CLASS_OF.bind_call(error)}: #{message}" if frames.last
      end
    end

    def finish
      @trace.disable
      stack.reverse_each { |frame| close_frame(frame) }
      stack.clear
    end

    def start
      @trace = TracePoint.new(:call, :return, :line, :raise, :b_call, :b_return) do |trace|
        handle(trace)
      rescue StandardError => e
        warn "pyflowlens: recording problem (your program keeps running): #{e.class}: #{e.message}" unless @complained
        @complained = true
      end
      at_exit { finish }
      @trace.enable
    end
  end

  start
end
