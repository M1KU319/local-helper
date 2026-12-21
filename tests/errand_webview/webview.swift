// 一个不露面的 WKWebView：从标准输入一行一个 JSON {"id":1,"load":"http://…"}、{"id":2,"js":"return …"}（异步函数体）
// 或 {"id":3,"run":"…"}（同步求值：页面跟着跳走也先回话，点按钮用它），结果一行一个 JSON。
// 视图放在一个屏幕外、全透明、不抢焦点的窗口里，并关掉遮挡检测：不然 WebKit 当它看不见，每两次请求之间把网页进程挂起，
// 网页里的定时器不走，一段异步脚本还没回话页面就跳走时回话会丢（2026-12-21 考卷里一次点击挂住，就是这样）。
import AppKit
import WebKit
final class Page: NSObject, WKNavigationDelegate, WKUIDelegate {
    let web: WKWebView; let window: NSWindow; var waiting: ((String?) -> Void)?
    override init() {
        let c = WKWebViewConfiguration(); c.websiteDataStore = .nonPersistent()
        web = WKWebView(frame: NSRect(x: 0, y: 0, width: 1200, height: 1600), configuration: c)
        window = NSWindow(contentRect: NSRect(x: -20000, y: -20000, width: 1200, height: 1600), styleMask: [.borderless], backing: .buffered, defer: false)
        super.init()
        web.navigationDelegate = self; web.uiDelegate = self
        window.alphaValue = 0; window.ignoresMouseEvents = true; window.contentView = web
        web.setValue(false, forKey: "windowOcclusionDetectionEnabled"); window.orderFrontRegardless()
    }
    func webView(_ w: WKWebView, didFinish n: WKNavigation!) { waiting?(nil); waiting = nil }
    func webView(_ w: WKWebView, didFailProvisionalNavigation n: WKNavigation!, withError e: Error) { waiting?("\(e)"); waiting = nil }
}
func put(_ o: [String: Any]) { let d = try! JSONSerialization.data(withJSONObject: o); FileHandle.standardOutput.write(d + Data([10])) }
let app = NSApplication.shared; app.setActivationPolicy(.accessory)
let page = Page()
Thread.detachNewThread {
    while let l = readLine() {
        let m = try! JSONSerialization.jsonObject(with: Data(l.utf8)) as! [String: Any], id = m["id"]!
        DispatchQueue.main.async {
            if let u = m["load"] as? String { page.waiting = { e in put(["id": id, "error": e ?? NSNull()]) }; page.web.load(URLRequest(url: URL(string: u)!)) }
            else if let code = m["run"] as? String { page.web.evaluateJavaScript(code) { v, e in
                put(e.map { ["id": id, "error": "\(($0 as NSError).userInfo["WKJavaScriptExceptionMessage"] ?? $0)"] } ?? ["id": id, "value": v ?? NSNull()]) } }
            else { page.web.callAsyncJavaScript(m["js"] as! String, arguments: [:], in: nil, in: .page) { r in
                switch r { case .success(let v): put(["id": id, "value": v]); case .failure(let e): put(["id": id, "error": "\((e as NSError).userInfo["WKJavaScriptExceptionMessage"] ?? e)"]) } } }
        }
    }
    exit(0)
}
app.run()
