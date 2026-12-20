// 一个不露面的 WKWebView：从标准输入一行一个 JSON {"id":1,"load":"http://…"} 或 {"id":2,"js":"return …"}，结果一行一个 JSON。
import AppKit
import WebKit
final class Page: NSObject, WKNavigationDelegate, WKUIDelegate {
    let web: WKWebView; var waiting: ((String?) -> Void)?
    override init() {
        let c = WKWebViewConfiguration(); c.websiteDataStore = .nonPersistent()
        web = WKWebView(frame: NSRect(x: 0, y: 0, width: 1200, height: 1600), configuration: c); super.init()
        web.navigationDelegate = self; web.uiDelegate = self
    }
    func webView(_ w: WKWebView, didFinish n: WKNavigation!) { waiting?(nil); waiting = nil }
    func webView(_ w: WKWebView, didFailProvisionalNavigation n: WKNavigation!, withError e: Error) { waiting?("\(e)"); waiting = nil }
}
func put(_ o: [String: Any]) { let d = try! JSONSerialization.data(withJSONObject: o); FileHandle.standardOutput.write(d + Data([10])) }
let app = NSApplication.shared; app.setActivationPolicy(.prohibited)
let page = Page()
Thread.detachNewThread {
    while let l = readLine() {
        let m = try! JSONSerialization.jsonObject(with: Data(l.utf8)) as! [String: Any], id = m["id"]!
        DispatchQueue.main.async {
            if let u = m["load"] as? String { page.waiting = { e in put(["id": id, "error": e ?? NSNull()]) }; page.web.load(URLRequest(url: URL(string: u)!)) }
            else { page.web.callAsyncJavaScript(m["js"] as! String, arguments: [:], in: nil, in: .page) { r in
                switch r { case .success(let v): put(["id": id, "value": v]); case .failure(let e): put(["id": id, "error": "\((e as NSError).userInfo["WKJavaScriptExceptionMessage"] ?? e)"]) } } }
        }
    }
    exit(0)
}
app.run()
