// 一个不露面的 WKWebView：从标准输入一行一个 JSON {"id":1,"load":"http://…"}、{"id":2,"js":"return …"}（异步函数体）
// 或 {"id":3,"run":"…"}（同步求值：页面跟着跳走也先回话，点按钮用它），结果一行一个 JSON。{"id":4,"ax":true}：读屏软件从这个程序里看得到什么。
// 网页弹的 alert、confirm、prompt 真的停在那里，和 Chrome 一样网页里什么都不走：报一行 {"event":"dialog",…}，等 {"id":5,"answer":true,"text":"…"}。
// 下载（写着 attachment 的回话、<a download>）落进 HOME 的 Downloads，下完以前名字带 .crdownload：开始、下完各报一行。
// 视图放在一个屏幕外、全透明、不抢焦点的窗口里，并关掉遮挡检测：不然 WebKit 当它看不见，每两次请求之间把网页进程挂起，
// 网页里的定时器不走，一段异步脚本还没回话页面就跳走时回话会丢（2026-12-21 考卷里一次点击挂住，就是这样）。
// 只连得到本机：别的地址一律交给一个没人听的代理，连不上。考卷里模型想开哪个网址都行，不能真的上网。
// 屏幕记录（Screenpipe）走系统的辅助功能读窗口里的字，屏幕外、全透明的也读得到：编的网页会当成他看过的记进总账。所以程序、窗口、网页
// 对辅助功能都是空的（Hidden…），编出来的程序叫 local-helper-test，屏幕记录看到的 App 名就是它，搬运器按这个名字整个丢掉。
import AppKit
import Network
import WebKit
// 新旧两套辅助功能接口都关：NSAccessibility 的几个方法，和按属性名取的 accessibilityAttributeValue
final class HiddenApp: NSApplication {
    override func accessibilityChildren() -> [Any]? { [] }
    override func accessibilityWindows() -> [Any]? { [] }
    override func accessibilityMainWindow() -> Any? { nil }
    override func accessibilityFocusedWindow() -> Any? { nil }
    override var accessibilityFocusedUIElement: Any? { nil }
    override func accessibilityHitTest(_ point: NSPoint) -> Any? { nil }
    override func accessibilityAttributeValue(_ name: NSAccessibility.Attribute) -> Any? { name == .role ? NSAccessibility.Role.application.rawValue : nil }
}
final class HiddenWindow: NSWindow {
    override func isAccessibilityElement() -> Bool { false }
    override func accessibilityChildren() -> [Any]? { [] }
    override func accessibilityTitle() -> String? { nil }
    override func accessibilityHitTest(_ point: NSPoint) -> Any? { nil }
    override func accessibilityAttributeValue(_ name: NSAccessibility.Attribute) -> Any? { nil }
}
final class HiddenWeb: WKWebView {
    override func isAccessibilityElement() -> Bool { false }
    override func accessibilityChildren() -> [Any]? { [] }
    override var accessibilityFocusedUIElement: Any? { nil }
    override func accessibilityHitTest(_ point: NSPoint) -> Any? { nil }
    override func accessibilityAttributeValue(_ name: NSAccessibility.Attribute) -> Any? { nil }
}
/// 网页脚本发的请求（fetch），发出去、回完各报一行
let NET = """
(() => { const go = window.fetch, say = (m) => webkit.messageHandlers.net.postMessage(m); let n = 0;
window.fetch = function (u, o) { const m = { id: performance.timeOrigin + '-' + ++n, url: new URL(u.url ?? u, location.href).href, method: o?.method ?? 'GET', kind: 'fetch' };
say({ ...m, event: 'request' }); const p = go.apply(this, arguments), over = () => say({ ...m, event: 'requestfinished' }); p.then((r) => r.clone().text()).then(over, over); return p; }; })()
"""
final class Page: NSObject, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate, WKScriptMessageHandler {
    let web: WKWebView; let window: NSWindow; var waiting: ((String?) -> Void)?, asking: ((Bool, String?) -> Void)?, files: [ObjectIdentifier: (URL, String)] = [:], walk = 0, going: URLRequest?
    override init() {
        let c = WKWebViewConfiguration(); c.websiteDataStore = .nonPersistent()
        var nowhere = ProxyConfiguration(httpCONNECTProxy: .hostPort(host: "127.0.0.1", port: 9)); nowhere.excludedDomains = ["localhost", "127.0.0.1"]; c.websiteDataStore.proxyConfigurations = [nowhere]
        c.userContentController.addUserScript(WKUserScript(source: NET, injectionTime: .atDocumentStart, forMainFrameOnly: false))
        web = HiddenWeb(frame: NSRect(x: 0, y: 0, width: 1200, height: 1600), configuration: c)
        window = HiddenWindow(contentRect: NSRect(x: -20000, y: -20000, width: 1200, height: 1600), styleMask: [.borderless], backing: .buffered, defer: false)
        super.init()
        web.navigationDelegate = self; web.uiDelegate = self; c.userContentController.add(self, name: "net")
        window.alphaValue = 0; window.ignoresMouseEvents = true; window.contentView = web
        web.setValue(false, forKey: "windowOcclusionDetectionEnabled"); window.orderFrontRegardless()
    }
    func ask(_ type: String, _ message: String, _ text: String?, _ then: @escaping (Bool, String?) -> Void) { asking = then; put(["event": "dialog", "type": type, "message": message, "text": text ?? ""]) }
    func webView(_ w: WKWebView, runJavaScriptAlertPanelWithMessage m: String, initiatedByFrame f: WKFrameInfo, completionHandler done: @escaping () -> Void) { ask("alert", m, nil) { _, _ in done() } }
    func webView(_ w: WKWebView, runJavaScriptConfirmPanelWithMessage m: String, initiatedByFrame f: WKFrameInfo, completionHandler done: @escaping (Bool) -> Void) { ask("confirm", m, nil) { ok, _ in done(ok) } }
    func webView(_ w: WKWebView, runJavaScriptTextInputPanelWithPrompt m: String, defaultText t: String?, initiatedByFrame f: WKFrameInfo, completionHandler done: @escaping (String?) -> Void) { ask("prompt", m, t) { ok, text in done(ok ? text : nil) } }
    func webView(_ w: WKWebView, decidePolicyFor a: WKNavigationAction, decisionHandler done: @escaping (WKNavigationActionPolicy) -> Void) { if a.targetFrame?.isMainFrame ?? true { going = a.request }; done(a.shouldPerformDownload ? .download : .allow) }
    func webView(_ w: WKWebView, decidePolicyFor r: WKNavigationResponse, decisionHandler done: @escaping (WKNavigationResponsePolicy) -> Void) {
        done((r.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Disposition")?.hasPrefix("attachment") == true ? .download : .allow)
    }
    func webView(_ w: WKWebView, navigationAction: WKNavigationAction, didBecome d: WKDownload) { d.delegate = self }
    func webView(_ w: WKWebView, navigationResponse: WKNavigationResponse, didBecome d: WKDownload) { d.delegate = self }
    func download(_ d: WKDownload, decideDestinationUsing r: URLResponse, suggestedFilename name: String, completionHandler done: @escaping (URL?) -> Void) {
        let dir = URL(fileURLWithPath: ProcessInfo.processInfo.environment["HOME"]! + "/Downloads"), stem = (name as NSString).deletingPathExtension, ext = (name as NSString).pathExtension
        let file = (0...).lazy.map { dir.appendingPathComponent($0 == 0 ? name : "\(stem) (\($0)).\(ext)") }.first { !FileManager.default.fileExists(atPath: $0.path) && !FileManager.default.fileExists(atPath: $0.path + ".crdownload") }!      // 同名的，Chrome 加上 (1)
        files[ObjectIdentifier(d)] = (file, name); put(["event": "download", "name": name]); done(file.appendingPathExtension("crdownload"))
    }
    func downloadDidFinish(_ d: WKDownload) { let (file, name) = files[ObjectIdentifier(d)]!; try! FileManager.default.moveItem(at: file.appendingPathExtension("crdownload"), to: file); put(["event": "downloaded", "name": name, "error": NSNull()]) }
    func download(_ d: WKDownload, didFailWithError e: Error, resumeData: Data?) { put(["event": "downloaded", "name": files[ObjectIdentifier(d)]?.1 ?? "", "error": "canceled"]) }
    // 换一页的请求：网站回了第一个字就算回完
    func net(_ what: String) { put(["event": what, "id": "nav-\(walk)", "url": going?.url?.absoluteString ?? "", "method": going?.httpMethod ?? "GET", "kind": "document"]) }
    func webView(_ w: WKWebView, didStartProvisionalNavigation n: WKNavigation!) { walk += 1; net("request") }
    func webView(_ w: WKWebView, didCommit n: WKNavigation!) { net("requestfinished") }
    func userContentController(_ c: WKUserContentController, didReceive m: WKScriptMessage) { put(m.body as! [String: Any]) }
    func webView(_ w: WKWebView, didFinish n: WKNavigation!) { waiting?(nil); waiting = nil }
    func webView(_ w: WKWebView, didFailProvisionalNavigation n: WKNavigation!, withError e: Error) { net("requestfinished"); waiting?("\(e)"); waiting = nil }
}
/// 读屏软件问得到的每一样东西的种类：从程序往下走，两套接口都问；另问三个一步到位的（窗口、焦点、某一点上是什么）。
/// 在自己的进程里直接叫这些方法，不经系统的辅助功能接口，不要权限、不弹框。
func reachable(_ page: Page) -> [String] {
    var out: [String] = [], met = Set<ObjectIdentifier>()
    func walk(_ x: Any?) {
        guard let o = x as? NSObject, met.insert(ObjectIdentifier(o)).inserted, met.count < 500 else { return }
        if o !== NSApp { out.append(String(describing: type(of: o))) }
        let a = o as? NSAccessibilityProtocol
        for list in [a?.accessibilityChildren(), a?.accessibilityWindows(), o.accessibilityAttributeValue(.children) as? [Any], o.accessibilityAttributeValue(.windows) as? [Any]] { list?.forEach(walk) }
        for one in [a?.accessibilityMainWindow(), a?.accessibilityFocusedWindow(), o.accessibilityAttributeValue(.mainWindow), o.accessibilityAttributeValue(.focusedWindow), o.accessibilityAttributeValue(.focusedUIElement)] { walk(one) }
    }
    walk(NSApp); walk(NSApp.accessibilityFocusedUIElement); walk(NSApp.accessibilityHitTest(NSPoint(x: -19900, y: -19900)))
    for v in [page.window, page.web] as [NSObject] {               // 直接拿到窗口、网页的，往下也没有东西
        ((v as! NSAccessibilityProtocol).accessibilityChildren() ?? []).forEach(walk); (v.accessibilityAttributeValue(.children) as? [Any])?.forEach(walk)
        walk(v.accessibilityHitTest(NSPoint(x: -19900, y: -19900))); walk(v.accessibilityFocusedUIElement)
    }
    return out
}
func put(_ o: [String: Any]) { let d = try! JSONSerialization.data(withJSONObject: o); FileHandle.standardOutput.write(d + Data([10])) }
let app = HiddenApp.shared; app.setActivationPolicy(.accessory)
let page = Page()
Thread.detachNewThread {
    while let l = readLine() {
        let m = try! JSONSerialization.jsonObject(with: Data(l.utf8)) as! [String: Any], id = m["id"]!
        DispatchQueue.main.async {
            if let u = m["load"] as? String { page.waiting = { e in put(["id": id, "error": e ?? NSNull()]) }; page.web.load(URLRequest(url: URL(string: u)!)) }
            else if let ok = m["answer"] as? Bool { let done = page.asking; page.asking = nil; done?(ok, m["text"] as? String); put(["id": id, "value": true]) }
            else if m["ax"] != nil { put(["id": id, "value": ["app": NSRunningApplication.current.localizedName ?? "", "sees": reachable(page)] as [String: Any]]) }
            else if let code = m["run"] as? String { page.web.evaluateJavaScript(code) { v, e in
                put(e.map { ["id": id, "error": "\(($0 as NSError).userInfo["WKJavaScriptExceptionMessage"] ?? $0)"] } ?? ["id": id, "value": v ?? NSNull()]) } }
            else { page.web.callAsyncJavaScript(m["js"] as! String, arguments: [:], in: nil, in: .page) { r in
                switch r { case .success(let v): put(["id": id, "value": v]); case .failure(let e): put(["id": id, "error": "\((e as NSError).userInfo["WKJavaScriptExceptionMessage"] ?? e)"]) } } }
        }
    }
    exit(0)
}
app.run()
