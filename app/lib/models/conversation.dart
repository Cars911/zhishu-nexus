import 'message.dart';

class Conversation {
  final String id;
  final String title;
  String lastMessage;
  DateTime updatedAt;
  List<Message> messages;

  Conversation({
    required this.id,
    required this.title,
    required this.lastMessage,
    required this.updatedAt,
    required this.messages,
  });
}
