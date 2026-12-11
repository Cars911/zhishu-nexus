class Message {
  final String id;
  final String text;
  final bool isUser;
  final DateTime sentAt;

  Message({
    required this.id,
    required this.text,
    required this.isUser,
    required this.sentAt,
  });

  /// 返回一个字段被替换后的副本（用于流式增量追加文本）。
  Message copyWith({
    String? id,
    String? text,
    bool? isUser,
    DateTime? sentAt,
  }) {
    return Message(
      id: id ?? this.id,
      text: text ?? this.text,
      isUser: isUser ?? this.isUser,
      sentAt: sentAt ?? this.sentAt,
    );
  }
}
