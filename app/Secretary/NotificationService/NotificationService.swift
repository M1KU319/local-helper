import SecretaryLive
import UserNotifications

/// 通知扩展（接口 4.5）：从共享钥匙串组读推送私钥和 Mac 的推送发件公钥，解开推送，换上真的标题和摘要。
/// 说的那条、那个对话已经彻底删了的，不写原来的字。
/// 解不开、读不出删过哪些，或者快到时间了，就显示 Apple 看得到的占位字“有新消息”。
final class NotificationService: UNNotificationServiceExtension {
    private var placeholder: UNNotificationContent?
    private var deliver: ((UNNotificationContent) -> Void)?

    override func didReceive(_ request: UNNotificationRequest,
                             withContentHandler contentHandler: @escaping (UNNotificationContent) -> Void) {
        placeholder = request.content
        deliver = contentHandler
        do {
            let keychain = KeychainCredentialStore.forThisApp()
            guard let lh = request.content.userInfo["lh"] as? [AnyHashable: Any], let secrets = try keychain.pushSecrets()
            else { return contentHandler(request.content) }
            let message = try PushBox.open(lh, pushKey: secrets.key, macKeys: secrets.macKeys)
            let content = request.content.mutableCopy() as! UNMutableNotificationContent
            (content.title, content.body) = message.shown(erased: try keychain.erasedIDs())
            content.threadIdentifier = message.conversationID
            content.userInfo = ["conversation_id": message.conversationID, "message_id": message.messageID]
            contentHandler(content)
        } catch {
            contentHandler(request.content)
        }
    }

    override func serviceExtensionTimeWillExpire() {
        if let deliver, let placeholder { deliver(placeholder) }
    }
}
