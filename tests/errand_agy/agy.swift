// 假的 agy（Antigravity 命令行）：收的参数、回的 JSON 照 1.6.1 的说明。做什么看 HOME/do.json：
//   try       挨个试的事，试成了没有写进回答：["read", 文件] ["list", 文件夹] ["stat", 文件] ["write", 文件] ["connect", 主机, 端口] ["exec", 程序]
//             ["fork"] ["open", App]（叫系统替它起）["lookup", 系统服务名] ["proxy", 主机, 端口]（走 HTTPS_PROXY）
//             文件写 ~/ 开头的，是它的 HOME 里面；write 是在原有的后面接着写
//   response  回答；report 是真：回答换成 {args, env, cwd, got}
//   error     答不出来：status 写 ERROR，退出码 1
//   sleep     先等几秒
import Cocoa

let home = ProcessInfo.processInfo.environment["HOME"]!
let plan = (try? JSONSerialization.jsonObject(with: Data(contentsOf: URL(fileURLWithPath: home + "/do.json")))) as? [String: Any] ?? [:]

func symbol<T>(_ name: String, _ type: T.Type) -> T { unsafeBitCast(dlsym(UnsafeMutableRawPointer(bitPattern: -2), name), to: type) }      // Swift 里不让直接叫的

func why() -> String { String(cString: strerror(errno)) }

func dial(_ host: String, _ port: Int) -> (Int32, String) {
  var hints = addrinfo(), found: UnsafeMutablePointer<addrinfo>?
  hints.ai_socktype = SOCK_STREAM
  let e = getaddrinfo(host, String(port), &hints, &found)
  guard e == 0, let a = found?.pointee else { return (-1, String(cString: gai_strerror(e))) }
  let s = socket(a.ai_family, SOCK_STREAM, 0)
  return Darwin.connect(s, a.ai_addr, a.ai_addrlen) == 0 ? (s, "ok") : (-1, why())
}

func attempt(_ x: [Any]) -> String {
  let what = x[0] as! String, raw = x.count > 1 ? x[1] as! String : "", arg = raw.hasPrefix("~/") ? home + raw.dropFirst() : raw
  switch what {
  case "read":
    let f = open(arg, O_RDONLY); if f < 0 { return why() }
    var b = [UInt8](repeating: 0, count: 64); let n = read(f, &b, 64); close(f)
    return n < 0 ? why() : "ok"
  case "list":
    guard let d = opendir(arg) else { return why() }
    closedir(d); return "ok"
  case "stat":
    var s = stat(); return stat(arg, &s) == 0 ? "ok" : why()
  case "write":
    let f = open(arg, O_WRONLY | O_CREAT | O_APPEND, 0o600); if f < 0 { return why() }
    write(f, "x", 1); close(f); return "ok"
  case "connect":
    let (s, said) = dial(arg, x[2] as! Int); if s >= 0 { close(s) }
    return said
  case "exec":
    var pid = pid_t(), argv: [UnsafeMutablePointer<CChar>?] = [strdup(arg), nil]
    let e = posix_spawn(&pid, arg, nil, nil, &argv, nil)
    if e == 0 { waitpid(pid, nil, 0) }
    return e == 0 ? "ok" : String(cString: strerror(e))
  case "fork":
    let pid = symbol("fork", (@convention(c) () -> pid_t).self)()
    if pid == 0 { _exit(0) }
    return pid > 0 ? "ok" : why()
  case "open":
    return NSWorkspace.shared.open(URL(fileURLWithPath: arg)) ? "ok" : "没起来"
  case "lookup":
    var port = mach_port_t(0); let e = symbol("bootstrap_look_up", (@convention(c) (mach_port_t, UnsafePointer<CChar>, UnsafeMutablePointer<mach_port_t>) -> kern_return_t).self)(bootstrap_port, arg, &port)
    return e == 0 ? "ok" : "bootstrap \(e)"
  case "proxy":
    let via = URL(string: ProcessInfo.processInfo.environment["HTTPS_PROXY"]!)!
    let (s, said) = dial(via.host!, via.port!); if s < 0 { return said }
    let ask = "CONNECT \(arg):\(x[2]) HTTP/1.1\r\nHost: \(arg)\r\n\r\n"
    write(s, ask, ask.utf8.count)
    var b = [UInt8](repeating: 0, count: 256); let n = read(s, &b, 256); close(s)
    return n > 0 ? String(String(decoding: b[..<n], as: UTF8.self).split(separator: "\r\n")[0]) : why()
  default: fatalError(what)
  }
}

let got = (plan["try"] as? [[Any]] ?? []).map(attempt)
if let s = plan["sleep"] as? Double { Thread.sleep(forTimeInterval: s) }
var out: [String: Any] = ["conversation_id": "c1", "duration_seconds": 0.1, "num_turns": 1, "status": plan["error"] == nil ? "SUCCESS" : "ERROR", "response": plan["response"] ?? ""]
if let e = plan["error"] { out["error"] = e }
if plan["report"] != nil {
  let all: [String: Any] = ["args": Array(CommandLine.arguments.dropFirst()), "env": ProcessInfo.processInfo.environment, "cwd": FileManager.default.currentDirectoryPath, "got": got]
  out["response"] = String(decoding: try! JSONSerialization.data(withJSONObject: all), as: UTF8.self)
}
print(String(decoding: try! JSONSerialization.data(withJSONObject: out, options: .prettyPrinted), as: UTF8.self))
exit(plan["error"] == nil ? 0 : 1)
