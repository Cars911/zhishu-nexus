import 'package:flutter/material.dart';
import '../models/conversation.dart';
import 'conversation_tile.dart';

class ConversationList extends StatelessWidget {
  final List<Conversation> conversations;
  final String? selectedId;
  final ValueChanged<String> onSelect;

  const ConversationList({
    super.key,
    required this.conversations,
    required this.selectedId,
    required this.onSelect,
  });

  @override
  Widget build(BuildContext context) {
    return ListView.separated(
      itemCount: conversations.length,
      separatorBuilder: (_, __) =>
          const Divider(height: 1, indent: 16, endIndent: 16),
      itemBuilder: (_, int i) {
        final Conversation c = conversations[i];
        return ConversationTile(
          conversation: c,
          selected: c.id == selectedId,
          onTap: () => onSelect(c.id),
        );
      },
    );
  }
}
