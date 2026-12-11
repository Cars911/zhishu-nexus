import '../config/app_config.dart';
import '../models/conversation.dart';
import '../models/message.dart';
import 'api_client.dart';

/// 数据仓储：对接真实后端（[AppConfig.useMockData] 已强制为 false）。
///
/// 后端 /v1/data/conversations 返回的是扁平消息行（无会话分组），
/// 这里整体映射为单个 [Conversation]（id="history"）以复用现有列表 UI。
class ChatRepository {
  final ApiClient _api = ApiClient();

  /// 当前用户名：后端以 token 中的真实用户名为准。
  ///
  /// 关键：routers/data.py 的 _resolve_user_id 会忽略 query 里的 user_id、
  /// 直接取 get_current_user 的真实用户名；若传一个与 token 不符的 user_id
  /// （且非管理员）会直接返回 403。因此这里传空串，由后端按 token 身份收敛。
  /// 后续若要从 JWT 解析展示用用户名，可在此替换。
  static const String defaultUserId = '';

  Future<List<Conversation>> load() async {
    final List<dynamic> raw =
        await _api.getConversations(defaultUserId, limit: 50);
    return <Conversation>[_mapHistory(raw)];
  }

  Conversation _mapHistory(List<dynamic> rows) {
    // 后端返回 ORDER BY id DESC（最新在前）。聊天界面需要正序（最旧在前），
    // 且 lastMessage / updatedAt 应取自最新一条（即列表第一条）。
    final List<Message> messages = <Message>[];
    String lastMessage = '';
    DateTime updatedAt = DateTime.now();
    bool hasFirst = false;

    for (final dynamic row in rows) {
      if (row is! Map<String, dynamic>) continue;
      final int id = _int(row['id'], 0);
      final String content = (row['content'] ?? '').toString();
      final String role = (row['role'] ?? 'assistant').toString();
      final int createdAt = _int(row['created_at'], 0);
      final DateTime ts =
          DateTime.fromMillisecondsSinceEpoch(createdAt * 1000);

      messages.add(
        Message(
          id: id.toString(),
          text: content,
          isUser: role == 'user',
          sentAt: ts,
        ),
      );
      if (!hasFirst) {
        lastMessage = content;
        updatedAt = ts;
        hasFirst = true;
      }
    }

    // 转成正序：最旧在前、最新在后，符合对话时间线。
    messages.sort((Message a, Message b) => a.sentAt.compareTo(b.sentAt));

    return Conversation(
      id: 'history',
      title: '对话历史',
      lastMessage: lastMessage,
      updatedAt: updatedAt,
      messages: messages,
    );
  }

  static int _int(Object? v, int fallback) {
    if (v is int) return v;
    if (v is num) return v.toInt();
    return fallback;
  }
}
