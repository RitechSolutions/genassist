import Foundation
#if canImport(UIKit)
import UIKit
#endif

public struct ChatMetadata: Codable {
    public let userInfo: [String: String]
    public let additionalData: [String: String]
    
    public init(userInfo: [String: String], additionalData: [String: String] = [:]) {
        self.userInfo = userInfo
        self.additionalData = additionalData
    }
    public func getMetadata() -> [String: String] {
        var metadata: [String: String] = userInfo
        metadata.merge(additionalData) { (_, new) in new }
        return metadata
    }
}

public struct StartConversationResponse: Codable {
    public let message: String
    public let agentId: String
    public let conversationId: String
    public let agentWelcomeMessage: String?
    public let agentWelcomeTitle: String?
    public let agentHasWelcomeImage: Bool?
    public let agentPossibleQueries: [String]?
    public let agentThinkingPhrases: [String]?
    
    enum CodingKeys: String, CodingKey {
        case message
        case agentId = "agent_id"
        case conversationId = "conversation_id"
        case agentWelcomeMessage = "agent_welcome_message"
        case agentWelcomeTitle = "agent_welcome_title"
        case agentHasWelcomeImage = "agent_has_welcome_image"
        case agentPossibleQueries = "agent_possible_queries"
        case agentThinkingPhrases = "agent_thinking_phrases"
    }
    public func toJSON() -> [String: Any] {
        return [
            "conversationId": conversationId,
            "agentWelcomeMessage": agentWelcomeMessage,
            "agentWelcomeTitle": agentWelcomeTitle,
            "agentHasWelcomeImage": agentHasWelcomeImage,
            "agentPossibleQueries": agentPossibleQueries,
            "agentThinkingPhrases": agentThinkingPhrases

        ]
    }
}
public struct AgentConfiguration: Identifiable, Decodable, Encodable {
    public let id = UUID()
    public let agentId: String
    public let conversationId: String
    public let agentWelcomeMessage: String?
    public let agentWelcomeTitle: String?
    public let agentWelcomeImage: String?
    public let agentPossibleQueries: [String]?
    public let agentThinkingPhrases: [String]?
    
    public init(agentId: String, conversationId: String, agentWelcomeMessage: String?, agentWelcomeTitle: String?, agentWelcomeImage: String?, agentPossibleQueries: [String]?, agentThinkingPhrases: [String]?) {
        self.agentId = agentId
        self.conversationId = conversationId
        self.agentWelcomeMessage = agentWelcomeMessage
        self.agentWelcomeTitle = agentWelcomeTitle
        self.agentWelcomeImage = agentWelcomeImage
        self.agentPossibleQueries = agentPossibleQueries
        self.agentThinkingPhrases = agentThinkingPhrases
    }
}
public struct Message: Codable, Sendable {
    public let createTime: String
    public let startTime: Double
    public let endTime: Double
    public let speaker: String
    public let text: String
    public let id: String?
    public let type: String?
    public let feedback: [String]?
    
    public init(createTime: String, startTime: Double, endTime: Double, speaker: String, text: String, id: String? = nil, type: String? = nil, feedback: [String]? = nil) {
        self.createTime = createTime
        self.startTime = startTime
        self.endTime = endTime
        self.speaker = speaker
        self.text = text
        self.id = id
        self.type = type
        self.feedback = feedback
    }
    
    enum CodingKeys: String, CodingKey {
        case createTime = "create_time"
        case startTime = "start_time"
        case endTime = "end_time"
        case speaker
        case text
        case id
        case type
        case feedback
    }
    
    public var createDate: Date? {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return formatter.date(from: createTime)
    }
    
    public func toJSON() -> [String: Any] {
        return [
            "create_time": createTime,
            "start_time": startTime,
            "end_time": endTime,
            "speaker": speaker,
            "text": text
        ]
    }
}

public struct ConversationResponse: Codable {
    public let operatorId: String
    public let dataSourceId: String
    public let recordingId: String?
    public let transcription: String? // Can be null
    public let conversationDate: String
    public let customerId: String?
    public let threadId: String?
    public let wordCount: Int
    public let customerRatio: Int
    public let agentRatio: Int
    public let duration: Int
    public let status: String
    public let conversationType: String
    public let id: String
    public let createdAt: String
    public let updatedAt: String
    public let recording: String?
    public let analysis: String?
    public let inProgressHostilityScore: Int?
    public let supervisorId: String?
    public let topic: String?
    public let negativeReason: String?
    public let feedback: String?
    public let messages: [Message]?

    enum CodingKeys: String, CodingKey {
        case operatorId = "operator_id"
        case dataSourceId = "data_source_id"
        case recordingId = "recording_id"
        case transcription
        case conversationDate = "conversation_date"
        case customerId = "customer_id"
        case threadId = "thread_id"
        case wordCount = "word_count"
        case customerRatio = "customer_ratio"
        case agentRatio = "agent_ratio"
        case duration
        case status
        case conversationType = "conversation_type"
        case id
        case createdAt = "created_at"
        case updatedAt = "updated_at"
        case recording
        case analysis
        case inProgressHostilityScore = "in_progress_hostility_score"
        case supervisorId = "supervisor_id"
        case topic
        case negativeReason = "negative_reason"
        case feedback
        case messages
    }
}

private actor WebSocketManager {
    private var webSocketTask: URLSessionWebSocketTask?
    private var isConnected = false
    
    func connect(url: URL, headers: [String: String] = [:]) {
        GenassistLog.debug("WebSocket: Connecting to \(GenassistLog.redact(url.absoluteString))")
        var request = URLRequest(url: url)
        for (key, value) in headers {
            request.addValue(value, forHTTPHeaderField: key)
        }
        webSocketTask = URLSession.shared.webSocketTask(with: request)
        webSocketTask?.resume()
        isConnected = true
        GenassistLog.debug("WebSocket: Connected")
    }

    func disconnect() {
        GenassistLog.debug("WebSocket: Disconnecting")
        webSocketTask?.cancel(with: .normalClosure, reason: nil)
        webSocketTask = nil
        isConnected = false
        GenassistLog.debug("WebSocket: Disconnected")
    }

    func receiveMessage() async throws -> Message? {
        guard isConnected, let task = webSocketTask else {
            GenassistLog.debug("WebSocket: Not connected or task is nil")
            return nil
        }

        GenassistLog.debug("WebSocket: Waiting for message...")
        let message = try await task.receive()

        switch message {
        case .string(let text):
            GenassistLog.debug("WebSocket: Received string frame (\(text.utf8.count) bytes)")
            if let data = text.data(using: .utf8) {
                let json = try JSONSerialization.jsonObject(with: data) as? [String: Any]
                GenassistLog.debug("WebSocket: Frame type: \(json?["type"] as? String ?? "unknown")")
                if let type = json?["type"] as? String,
                   type == "message",
                   let payload = json?["payload"] as? [String: Any] {
                    GenassistLog.debug("WebSocket: Found message payload")
                    let messageData = try JSONSerialization.data(withJSONObject: payload)
                    return try JSONDecoder().decode(Message.self, from: messageData)
                }
            }
        case .data(let data):
            GenassistLog.debug("WebSocket: Received data frame (\(data.count) bytes)")
            let json = try JSONSerialization.jsonObject(with: data) as? [String: Any]
            GenassistLog.debug("WebSocket: Frame type: \(json?["type"] as? String ?? "unknown")")
            if let type = json?["type"] as? String,
               type == "message",
               let payload = json?["payload"] as? [String: Any] {
                GenassistLog.debug("WebSocket: Found message payload")
                let messageData = try JSONSerialization.data(withJSONObject: payload)
                return try JSONDecoder().decode(Message.self, from: messageData)
            }
        @unknown default:
            GenassistLog.debug("WebSocket: Received unknown message type")
            return nil
        }
        GenassistLog.debug("WebSocket: No valid message found in payload")
        return nil
    }
}

@MainActor
public class ChatService {
    private let baseURL: String
    private let apiKey: String
    private let metadata: ChatMetadata
    private let tenant: String?
    private let customerId: String?
    private var conversationId: String?
    private let webSocketManager = WebSocketManager()
    private var messageTask: Task<Void, Never>?
    
    private var storageKey: String {
        return "genassist_conversation_id\(keySuffix)"
    }
    
    private var lastStartTimeKey: String {
        return "genassist_last_start_conversation_time\(keySuffix)"
    }
    
    private var messagesKey: String {
        return "genassist_conversation_messages\(keySuffix)"
    }
    
    private var agentConfigKey: String {
        return "genassist_agent_config\(keySuffix)"
    }

    /// UserDefaults flag (not sensitive) set on an install's first run, once the Keychain is ready.
    private var secureStoreReadyKey: String {
        return "genassist_secure_store_ready\(keySuffix)"
    }

    /// Sensitive values (the conversation ID and the agent configuration) live here, not in UserDefaults.
    private let secureStore: any SecureValueStore
    /// The last value written to the Keychain per key, to skip rewriting it on every message.
    private var secureValuesWritten: [String: Data] = [:]

    /// The chat history lives here (an encrypted file kept out of backups), not in UserDefaults.
    private let historyStore: any ProtectedDataStore
    /// Whether the saved history has been read into `messages`. Until it is, the history is
    /// never written, so a saved history that cannot be read yet (the device is locked) is
    /// never replaced by a shorter one.
    private var historyLoaded = false
    /// A read of the saved history was put off (the device was locked). When it is read later,
    /// the chat screen gets the whole history again through `historyReloadHandler`.
    private var historyLoadDeferred = false
    /// The last message read from the saved history (the file, or an older SDK version's
    /// copy). Messages newer than it are fetched from the server; it is not `messages.last`,
    /// which after a launch before the first unlock is a message from this session.
    private var lastSavedMessage: Message?
    /// The last save of the history was not written; it is tried again once the device is unlocked.
    private var historySaveFailed = false
    nonisolated(unsafe) private var protectedDataObserver: NSObjectProtocol?

    private var keySuffix: String {
        var components: [String] = []
        if let tenant = tenant {
            components.append("_tenant_\(tenant)")
        }
        if let customerId = customerId {
            components.append("_customer_\(customerId)")
        }
        return components.joined()
    }
    

    private var agentConfig: AgentConfiguration?

    /// Records a new message in `messages`, saves it and passes it to the screen.
    private var messageHandler: ((Message) -> Void)?
    /// The screen's own handler, without the recording: for messages already in `messages`.
    private var screenMessageHandler: ((Message) -> Void)?
    private var historyReloadHandler: (([Message]) -> Void)?
    private var messages: [Message] = []
    private var lastStartConversationTime: Date? // Track last startConversation time
    private var startConversationPath: String?
    private var updateConversationPath: String?
    private let useWs: Bool
    
    public convenience init(baseURL: String, apiKey: String, metadata: ChatMetadata, startConversationPath: String? = nil, updateConversationPath: String? = nil, useWs: Bool = true, tenant: String? = nil, customerId: String? = nil) {
        self.init(baseURL: baseURL, apiKey: apiKey, metadata: metadata, startConversationPath: startConversationPath, updateConversationPath: updateConversationPath, useWs: useWs, tenant: tenant, customerId: customerId, secureStore: KeychainStore(), historyStore: ProtectedFileStore())
    }
    
    /// `secureStore` is the Keychain in apps; tests pass an in-memory store, since a test
    /// process has no Keychain entitlement. `historyStore` holds the chat history.
    init(baseURL: String, apiKey: String, metadata: ChatMetadata, startConversationPath: String? = nil, updateConversationPath: String? = nil, useWs: Bool = true, tenant: String? = nil, customerId: String? = nil, secureStore: any SecureValueStore, historyStore: any ProtectedDataStore) {
        self.secureStore = secureStore
        self.historyStore = historyStore
        self.baseURL = baseURL.hasSuffix("/") ? String(baseURL.dropLast()) : baseURL
        self.apiKey = apiKey
        self.metadata = metadata
        self.startConversationPath = startConversationPath
        self.updateConversationPath = updateConversationPath
        self.useWs = useWs
        self.tenant = tenant
        self.customerId = customerId
        loadSavedConversation()
        #if canImport(UIKit)
        protectedDataObserver = NotificationCenter.default.addObserver(
            forName: UIApplication.protectedDataDidBecomeAvailableNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor in self?.protectedDataDidBecomeAvailable() }
        }
        #endif
    }

    deinit {
        if let protectedDataObserver {
            NotificationCenter.default.removeObserver(protectedDataObserver)
        }
    }
    
    public func setMessageHandler(_ handler: @escaping (Message) -> Void) {
        self.screenMessageHandler = handler
        self.messageHandler = { [weak self] message in
            self?.messages.append(message)
            self?.saveConversation()
            handler(message)
        }
    }

    /// Called with the whole history when it changes other than by a new message at the end:
    /// a saved history that could only be read once the device was unlocked (after the chat
    /// screen had already called `getMessages()`), or older server messages fetched into it.
    /// The screen should replace its list with this one.
    public func setHistoryReloadHandler(_ handler: @escaping ([Message]) -> Void) {
        self.historyReloadHandler = handler
    }
    
    public func getPossibleQueries() -> [String] {
        return agentConfig?.agentPossibleQueries ?? []
    }
    
    public func getThinkingPhrases() -> [String] {
        return agentConfig?.agentThinkingPhrases ?? []
    }
    
    public func getWelcomeMessage() -> WelcomeScreenData? {
        let title = agentConfig?.agentWelcomeTitle ?? ""
        let queries = agentConfig?.agentPossibleQueries ?? []
        if let welcomeMessageText = agentConfig?.agentWelcomeMessage {
            return WelcomeScreenData(
                title: title,
                description: welcomeMessageText,
                imageURL: agentConfig?.agentWelcomeImage,
                possibleQueries: queries
            )
        }
        return nil
    }
    

    
    /// Readies the Keychain for this tenant and customer.
    ///
    /// Keychain items outlive the app: they are still there after it is deleted and
    /// installed again, while UserDefaults are not. So on an install's first run, any item
    /// already in the Keychain belongs to an earlier install and is removed.
    ///
    /// Returns true once that is done. It is marked done only when both items are gone: a
    /// launch in the background before the device's first unlock cannot touch the Keychain,
    /// and the clean-up is then tried again on the next read or write.
    @discardableResult
    private func prepareSecureStore() -> Bool {
        let defaults = UserDefaults.standard
        if defaults.bool(forKey: secureStoreReadyKey) { return true }
        let conversationRemoved = secureStore.remove(forKey: storageKey)
        let agentConfigRemoved = secureStore.remove(forKey: agentConfigKey)
        guard conversationRemoved && agentConfigRemoved else { return false }
        defaults.set(true, forKey: secureStoreReadyKey)
        return true
    }

    /// Reads a sensitive value from the Keychain. If an older SDK version left it in
    /// UserDefaults, it is moved to the Keychain first and removed from UserDefaults.
    /// When the move fails, the old value is still returned so the chat keeps working,
    /// and the move is tried again on the next start.
    private func loadSecureValue(forKey key: String) -> Data? {
        let defaults = UserDefaults.standard
        let storeReady = prepareSecureStore()
        if let legacy = defaults.object(forKey: key) {
            if let data = (legacy as? Data) ?? (legacy as? String).map({ Data($0.utf8) }) {
                if storeReady, secureStore.set(data, forKey: key) {
                    defaults.removeObject(forKey: key)
                    secureValuesWritten[key] = data
                }
                return data
            }
            // Not a value this SDK wrote: drop it and read the Keychain instead. UserDefaults
            // is not read again, since a value from the registration domain cannot be removed.
            defaults.removeObject(forKey: key)
        }
        // Until the clean-up is done, an item in the Keychain may belong to an earlier install.
        guard storeReady else { return nil }
        let data = secureStore.data(forKey: key)
        secureValuesWritten[key] = data
        return data
    }

    /// Writes a sensitive value to the Keychain, unless that exact value is already there.
    /// A refused write is tried again on the next save, since the value is then not marked written.
    private func saveSecureValue(_ data: Data, forKey key: String) {
        guard secureValuesWritten[key] != data else { return }
        // The clean-up runs first, so it can never remove the value written here.
        guard prepareSecureStore(), secureStore.set(data, forKey: key) else { return }
        secureValuesWritten[key] = data
        // A copy an older SDK version left (when moving it failed) would be read first on the
        // next launch and win over this newer value, and it would stay readable in UserDefaults.
        UserDefaults.standard.removeObject(forKey: key)
    }

    private func loadSavedConversation() {
        if let savedConversationIdData = loadSecureValue(forKey: storageKey),
           let savedConversationId = String(data: savedConversationIdData, encoding: .utf8) {
            self.conversationId = savedConversationId
            GenassistLog.debug("Loaded saved conversation")

           
        }
        if let lastStartTimeInterval = UserDefaults.standard.object(forKey: lastStartTimeKey) as? Double {
            self.lastStartConversationTime = Date(timeIntervalSince1970: lastStartTimeInterval)
            GenassistLog.debug("Loaded last startConversation time: \(self.lastStartConversationTime!)")
        }
        if loadHistoryIfNeeded() {
            fetchMessagesSinceLastSaved()
        }
        
        // Load the saved agent configuration (includes the possible queries)
        if let savedConfig = loadSecureValue(forKey: agentConfigKey) {
            do {
            let decodedConfig = try JSONDecoder().decode(AgentConfiguration.self, from: savedConfig)
            
            self.agentConfig = decodedConfig
            GenassistLog.debug("Loaded saved agent configuration")
            } catch {
                GenassistLog.debug("Failed to decode saved agent configuration: \(GenassistLog.redact(error))")
                self.agentConfig = nil
            }
        }
        
    }
    
    private func saveConversation() {
        if let conversationId = conversationId {
            saveSecureValue(Data(conversationId.utf8), forKey: storageKey)
            GenassistLog.debug("Saved conversation")
        }

        if let lastStart = lastStartConversationTime {
            UserDefaults.standard.set(lastStart.timeIntervalSince1970, forKey: lastStartTimeKey)
            GenassistLog.debug("Saved last startConversation time: \(lastStart)")
        }
        saveHistory()
        saveAgentConfig()
    }

    // MARK: - Chat history

    /// Reads the saved history into `messages`, once. An older SDK version's history in
    /// UserDefaults is moved into the protected file here. Messages that arrived before the
    /// history could be read are kept after the saved ones.
    ///
    /// Returns false while the saved history cannot be read (the device is locked); it is
    /// read once the device is unlocked, or on the next call.
    @discardableResult
    private func loadHistoryIfNeeded() -> Bool {
        if historyLoaded { return true }
        var saved: [Message] = []
        switch historyStore.read(forKey: messagesKey) {
        case .unavailable:
            GenassistLog.debug("Saved messages can't be read until the device is unlocked")
            historyLoadDeferred = true
            return false
        case .absent:
            break
        case .data(let data):
            saved = decodeMessages(data) ?? []
        }
        historyLoaded = true
        let live = messages
        messages = merging(live, after: saved)
        GenassistLog.debug("Loaded saved messages: \(saved.count)")
        if UserDefaults.standard.object(forKey: messagesKey) != nil {
            saveHistory() // moves the older SDK version's history out of UserDefaults
        }
        let liveIdentities = Set(live.map(Self.identity))
        lastSavedMessage = messages.last { !liveIdentities.contains(Self.identity(of: $0)) }
        if historyLoadDeferred {
            historyLoadDeferred = false
            notifyHistoryReloaded()
        }
        return true
    }

    /// Gives the chat screen the whole history. Sent on the next turn of the main queue, so a
    /// message the screen is adding now (this can run inside `messageHandler`) is in its list
    /// before the list is replaced.
    private func notifyHistoryReloaded() {
        guard historyReloadHandler != nil else { return }
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            self.historyReloadHandler?(self.messages)
        }
    }

    /// Writes `messages` to the protected file. While the saved history has not been read,
    /// nothing is written and the save is tried again once the device is unlocked.
    private func saveHistory() {
        guard loadHistoryIfNeeded() else {
            historySaveFailed = true
            return
        }
        let movingLegacy = takeLegacyHistory()
        let saved: Bool
        if messages.isEmpty {
            saved = historyStore.remove(forKey: messagesKey)
        } else {
            do {
                saved = historyStore.write(try JSONEncoder().encode(messages), forKey: messagesKey)
            } catch {
                GenassistLog.debug("Failed to encode messages: \(GenassistLog.redact(error))")
                saved = false
            }
        }
        historySaveFailed = !saved
        guard saved else { return }
        GenassistLog.debug("Saved messages: \(messages.count)")
        // The copy an older SDK version kept leaves UserDefaults only once the file holds it.
        if movingLegacy {
            UserDefaults.standard.removeObject(forKey: messagesKey)
        }
    }

    /// Puts the history an older SDK version kept in UserDefaults in front of `messages`.
    /// Returns true when there was one, to be removed once it is saved. It is read on every
    /// save until then: UserDefaults may be unreadable at a launch before the first unlock.
    private func takeLegacyHistory() -> Bool {
        let defaults = UserDefaults.standard
        guard defaults.object(forKey: messagesKey) != nil else { return false }
        if let data = defaults.data(forKey: messagesKey), let legacy = decodeMessages(data) {
            messages = merging(messages, after: legacy)
        }
        return true
    }

    private func decodeMessages(_ data: Data) -> [Message]? {
        do {
            return try JSONDecoder().decode([Message].self, from: data)
        } catch {
            GenassistLog.debug("Failed to decode saved messages: \(GenassistLog.redact(error))")
            return nil
        }
    }

    /// `earlier` followed by the messages of `later` it doesn't already have.
    private func merging(_ later: [Message], after earlier: [Message]) -> [Message] {
        let known = Set(earlier.map(Self.identity))
        return earlier + later.filter { !known.contains(Self.identity(of: $0)) }
    }

    private static let createTimeWithFraction: ISO8601DateFormatter = {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return formatter
    }()
    private static let createTimeWithoutFraction: ISO8601DateFormatter = {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return formatter
    }()

    /// Reads a message time in the API format ("2025-10-30T22:27:19.895000Z") or the one this
    /// SDK writes and the server may echo ("2025-10-30T22:39:31Z", "2025-10-30 22:39:31+00:00").
    private static func parseCreateTime(_ value: String) -> Date? {
        let normalized = value.replacingOccurrences(of: " ", with: "T")
        return createTimeWithFraction.date(from: normalized) ?? createTimeWithoutFraction.date(from: normalized)
    }

    /// The same message, whichever copy: the saved one, the one shown live, the server's. The
    /// server can return a time this SDK wrote in another format, so times are compared as
    /// instants (to the millisecond), not as text.
    private static func identity(of message: Message) -> String {
        guard let date = parseCreateTime(message.createTime) else {
            return message.createTime + message.text
        }
        return "\(Int64((date.timeIntervalSince1970 * 1000).rounded()))|\(message.text)"
    }

    /// Once the device is unlocked: reads a history that couldn't be read at launch, and
    /// writes a save that couldn't be written.
    private func protectedDataDidBecomeAvailable() {
        if !historyLoaded {
            guard loadHistoryIfNeeded() else { return }
            fetchMessagesSinceLastSaved()
        }
        if historySaveFailed {
            saveHistory()
        }
    }

    /// Asks the server for the messages newer than the last saved one, and adds them.
    ///
    /// The fetch starts after the last saved message, not `messages.last`: after a launch
    /// before the first unlock, `messages` already ends with this session's messages, and a
    /// reply sent while the app was closed would be skipped. Fetched copies of this session's
    /// messages are dropped by `identity(of:)`.
    private func fetchMessagesSinceLastSaved() {
        guard let savedConversationId = self.conversationId,
              let lastSaved = lastSavedMessage else { return }
        guard let parsedDate = Self.parseCreateTime(lastSaved.createTime) else {
            GenassistLog.debug("Failed to parse lastCreateTime: \(lastSaved.createTime)")
            return
        }
        // Always ask in the API format (with fractional seconds), one second after it
        let newStr = Self.createTimeWithFraction.string(from: parsedDate.addingTimeInterval(1))

        fetchNewMessages(conversationId: savedConversationId, fromCreateDatetime: newStr) { [weak self] result in
            switch result {
            case .success(let newMsgs):
                DispatchQueue.main.async {
                    // A New conversation started meanwhile: these belong to the old one.
                    guard self?.conversationId == savedConversationId else { return }
                    self?.addFetchedMessages(newMsgs, after: lastSaved)
                }
            case .failure(let error):
                GenassistLog.debug("Failed to fetch new messages: \(GenassistLog.redact(error))")
            }
        }
    }

    /// Adds the server's messages this history doesn't have, right after `lastSaved`, and saves.
    ///
    /// They are recorded here once and given to the screen's own handler, not to
    /// `messageHandler`, which would record each of them a second time. When this session's
    /// messages already follow `lastSaved` (a launch before the first unlock), the fetched ones
    /// go in front of them and the screen gets the whole history again instead.
    private func addFetchedMessages(_ fetched: [Message], after lastSaved: Message) {
        var known = Set(messages.map(Self.identity))
        let fresh = fetched.filter { known.insert(Self.identity(of: $0)).inserted }
        GenassistLog.debug("Appended \(fresh.count) new messages from API")
        guard !fresh.isEmpty else { return }
        let lastSavedIdentity = Self.identity(of: lastSaved)
        let insertAt = messages.lastIndex { Self.identity(of: $0) == lastSavedIdentity }
            .map { $0 + 1 } ?? messages.count
        if insertAt == messages.count {
            messages.append(contentsOf: fresh)
            fresh.forEach { screenMessageHandler?($0) }
        } else {
            messages.insert(contentsOf: fresh, at: insertAt)
            if historyReloadHandler != nil {
                notifyHistoryReloaded()
            } else {
                fresh.forEach { screenMessageHandler?($0) }
            }
        }
        saveConversation()
    }

    /// Saves the agent configuration to the Keychain. It holds the agent and conversation IDs.
    /// A refused write is tried again on the next save, since the value is then not marked written.
    private func saveAgentConfig() {
        guard let agentConfig else { return }
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys // same bytes for the same config, so unchanged values are not rewritten
        do {
            let agentConfigData = try encoder.encode(agentConfig)
            saveSecureValue(agentConfigData, forKey: agentConfigKey)
        } catch {
            GenassistLog.debug("Failed to encode agent configuration: \(GenassistLog.redact(error))")
        }
    }

    public func resetConversation() {
        messageTask?.cancel()
        messageTask = nil
        Task {
            await webSocketManager.disconnect()
        }
        conversationId = nil
        messages = []
        lastStartConversationTime = nil
        secureStore.remove(forKey: storageKey)
        secureStore.remove(forKey: agentConfigKey)
        secureValuesWritten = [:]
        // The old history is dropped, so it is never read back in later. A file that could
        // not be deleted now is removed (or replaced) on the next save.
        historyLoaded = true
        historyLoadDeferred = false
        lastSavedMessage = nil
        historySaveFailed = !historyStore.remove(forKey: messagesKey)
        UserDefaults.standard.removeObject(forKey: storageKey)
        UserDefaults.standard.removeObject(forKey: messagesKey)
        UserDefaults.standard.removeObject(forKey: agentConfigKey)
        UserDefaults.standard.removeObject(forKey: lastStartTimeKey)
    }
    
    public func updateMessage(index:Int, text:String) {
        let oldMessage = messages[index]
        messages[index] = Message(createTime: oldMessage.createTime, startTime: oldMessage.startTime, endTime: oldMessage.endTime, speaker: oldMessage.speaker, text: text)
        saveConversation()
    }
    
    public func hasActiveConversation() -> Bool {
        return conversationId != nil
    }
    
    public func getConversationId() -> String? {
        return conversationId
    }
    
    public func initializeConversation() async throws -> String {
        if let conversationId = conversationId {
            if useWs {
                connectWebSocket()
            }
            return conversationId
        }
        return try await startConversation()
    }
    
    public func startConversation() async throws -> String {
        let url = URL(string: "\(baseURL)/\(startConversationPath ?? "api/conversations/in-progress/start")")!
        
        let requestBody: [String: Any] = [
            "messages": [],
            "recorded_at": ISO8601DateFormatter().string(from: Date()),
            "data_source_id": "00000196-02d3-6026-a041-ec8564d4a316"
        ]
        
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.addValue("application/json", forHTTPHeaderField: "Content-Type")
        request.addValue(apiKey, forHTTPHeaderField: "x-api-key")
        if let tenant = tenant {
            request.addValue(tenant, forHTTPHeaderField: "X-Tenant-Id")
        }
        request.httpBody = try JSONSerialization.data(withJSONObject: requestBody)
        
        let (data, _) = try await URLSession.shared.data(for: request)
        GenassistLog.debug("Start conversation response: \(data.count) bytes")

        let response = try JSONDecoder().decode(StartConversationResponse.self, from: data)
        GenassistLog.debug("Start conversation response decoded")

        self.conversationId = response.conversationId
        self.lastStartConversationTime = Date() // Update last startConversation time
        saveConversation()
        if useWs {
            connectWebSocket()
        }
        let welcomeImage: String? = if response.agentHasWelcomeImage ?? false {
            "\(baseURL)/api/genagent/agents/configs/\(response.agentId)/welcome-image"
        } else {
            nil
        }
        self.agentConfig = AgentConfiguration(agentId: response.agentId, conversationId: response.conversationId, agentWelcomeMessage: response.agentWelcomeMessage, agentWelcomeTitle: response.agentWelcomeTitle, agentWelcomeImage: welcomeImage, agentPossibleQueries: response.agentPossibleQueries, agentThinkingPhrases: response.agentThinkingPhrases)
        saveAgentConfig()

        
//        // Create welcome message object
//        if let welcomeMessageText = response.agentWelcomeMessage {
//
//            
////            // Also send as regular message for backward compatibility
////            if let handler = messageHandler {
////                let now = Int64(Date().timeIntervalSince1970 * 1000)
////                let message = Message(
////                    createTime: ISO8601DateFormatter().string(from: Date()),
////                    startTime: Double(now) / 1000,
////                    endTime: Double(now) / 1000 + 0.01,
////                    speaker: "agent",
////                    text: welcomeMessageText
////                )
////                handler(message)
////            }
//        }
        
        return response.conversationId
    }
    
    public func sendMessage(_ message: String, extraMetadata: [String: Any]? = nil) async throws {
        guard let conversationId = conversationId else {
            throw NSError(domain: "ChatService", code: -1, userInfo: [NSLocalizedDescriptionKey: "Conversation not started"])
        }
        let now = Date()
        let startTime: Double
        if let lastStart = lastStartConversationTime {
            startTime = now.timeIntervalSince(lastStart)
        } else {
            startTime = 0.0
        }
        let chatMessage = Message(
            createTime: ISO8601DateFormatter().string(from: now),
            startTime: startTime,
            endTime: startTime + 0.01,
            speaker: "customer",
            text: message
        )
        if !useWs {
            messageHandler?(chatMessage)

        }
        
        let url = URL(string: "\(baseURL)/\(updateConversationPath ?? "api/conversations/in-progress/update")/\(conversationId)")!
        var request = URLRequest(url: url)
        request.httpMethod = "PATCH"
        request.addValue("application/json", forHTTPHeaderField: "Content-Type")
        request.addValue(apiKey, forHTTPHeaderField: "x-api-key")
        if let tenant = tenant {
            request.addValue(tenant, forHTTPHeaderField: "X-Tenant-Id")
        }
        
        // Merge base metadata with extra metadata
        var finalMetadata: [String: Any] = self.metadata.getMetadata()
        if let customerId = customerId { finalMetadata["customerId"] = customerId }
        if let extraMetadata = extraMetadata {
            for (key, value) in extraMetadata {
                finalMetadata[key] = value
            }
        }
        
        let body = ["messages": [chatMessage.toJSON()], "metadata": finalMetadata] as [String : Any]
        request.httpBody = try JSONSerialization.data(withJSONObject: body)
        
        let (data, response) = try await URLSession.shared.data(for: request)
        guard let httpResponse = response as? HTTPURLResponse,
              (200...299).contains(httpResponse.statusCode) else {
            throw NSError(domain: "ChatService", code: -1, userInfo: [NSLocalizedDescriptionKey: "Failed to send message"])
        }
        
        // If not using WebSocket, try to retrieve the response message from the update conversation response
        if !useWs {
            
            do {
                let responseData = try JSONSerialization.jsonObject(with: data) as? [String: Any]
                
                if let responseMessages = responseData?["messages"] as? [[String: Any]] {

                    // Look for the latest agent message in the response
                    for messageData in responseMessages.reversed() {
                        if let speaker = messageData["speaker"] as? String, speaker == "agent",
                           let text = messageData["text"] as? String,
                           let createTime = messageData["create_time"] as? String,
                           let startTime = messageData["start_time"] as? Double,
                           let endTime = messageData["end_time"] as? Double {
                            
                            let agentMessage = Message(
                                createTime: createTime,
                                startTime: startTime,
                                endTime: endTime,
                                speaker: speaker,
                                text: text
                            )
                            
                            // Only process if this is a new message we haven't seen before
                            if !messages.contains(where: { $0.createTime == createTime && $0.text == text }) {
                                messageHandler?(agentMessage)
                            }
                            break
                        }
                    }
                }
            } catch {
                GenassistLog.debug("Failed to parse update conversation response: \(GenassistLog.redact(error))")
            }
        }
    }
    
    public func connectWebSocket() {
        guard useWs else {
            GenassistLog.debug("WebSocket: WebSocket is disabled")
            return
        }
        
        guard let conversationId = conversationId else {
            GenassistLog.debug("WebSocket: No conversation ID available")
            return
        }
        
        var urlString = "\(baseURL.replacingOccurrences(of: "http", with: "ws"))/api/conversations/ws/\(conversationId)?api_key=\(apiKey)&lang=en&topics=message"
        if let tenant = tenant, let encodedTenant = tenant.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            urlString += "&X-Tenant-Id=\(encodedTenant)"
        }
        guard let url = URL(string: urlString) else {
            GenassistLog.debug("WebSocket: Invalid URL: \(GenassistLog.redact(urlString))")
            return
        }
        
        GenassistLog.debug("WebSocket: Connecting to URL: \(GenassistLog.redact(urlString))")
        messageTask?.cancel()
        
        var headers: [String: String] = [:]
        if let tenant = tenant {
            headers["X-Tenant-Id"] = tenant
        }
        
        messageTask = Task {
            await webSocketManager.connect(url: url, headers: headers)
            
            while !Task.isCancelled {
                do {
                    if let message = try await webSocketManager.receiveMessage() {
                        GenassistLog.debug("WebSocket: Processing received message")
                        messageHandler?(message)
                    }
                } catch {
                    if !Task.isCancelled {
                        GenassistLog.debug("WebSocket error: \(GenassistLog.redact(error))")
                    }
                    break
                }
            }
        }
    }
    
    public func disconnect() {
        messageTask?.cancel()
        messageTask = nil
        if useWs {
            Task {
                await webSocketManager.disconnect()
            }
        }
    }
    
    public func getMessages() -> [Message] {
        // A history that couldn't be read at launch (the device was locked) is read now.
        if !historyLoaded, loadHistoryIfNeeded() {
            fetchMessagesSinceLastSaved()
        }
        return messages
    }
    
    private func fetchNewMessages(conversationId: String, fromCreateDatetime: String, completion: @escaping (Result<[Message], Error>) -> Void) {
        guard let url = URL(string: "\(baseURL)/api/conversations/\(conversationId)?from_create_datetime_messages=\(fromCreateDatetime)") else {
            completion(.failure(NSError(domain: "ChatService", code: 400, userInfo: [NSLocalizedDescriptionKey: "Invalid URL"])))
            return
        }
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.addValue(apiKey, forHTTPHeaderField: "x-api-key")
        if let tenant = tenant {
            request.addValue(tenant, forHTTPHeaderField: "X-Tenant-Id")
        }
        let task = URLSession.shared.dataTask(with: request) { data, response, error in
            if let error = error {
                completion(.failure(error))
                return
            }
            guard let data = data else {
                completion(.failure(NSError(domain: "ChatService", code: 500, userInfo: [NSLocalizedDescriptionKey: "No data"])))
                return
            }
            do {
                let decoder = JSONDecoder()
                let conversationResp = try decoder.decode(ConversationResponse.self, from: data)
                // Use messages array directly if available, otherwise fallback to transcription string
                if let messages = conversationResp.messages {
                    completion(.success(messages))
                } else if let transcription = conversationResp.transcription,
                          let transcriptionData = transcription.data(using: .utf8) {
                    // Fallback: parse transcription string for backward compatibility
                    let newMessages = try decoder.decode([Message].self, from: transcriptionData)
                    completion(.success(newMessages))
                } else {
                    // No messages found
                    completion(.success([]))
                }
            } catch {
                // Log the error, never the response body (it holds the conversation)
                GenassistLog.debug("Failed to decode ConversationResponse (\(data.count) bytes). Error: \(GenassistLog.redact(error))")
                completion(.failure(error))
            }
        }
        task.resume()
    }
} 
