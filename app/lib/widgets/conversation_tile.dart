import 'package:flutter/material.dart';
import '../models/conversation.dart';
import '../theme/app_theme.dart';
import '../utils/time_ago.dart';

class ConversationTile extends StatelessWidget {
  final Conversation conversation;
  final bool selected;
  final VoidCallback onTap;

  const ConversationTile({
    super.key,
    required this.conversation,
    required this.selected,
    required this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    return ListTile(
      leading: CircleAvatar(
        backgroundColor: AppTheme.brand.withValues(alpha: 0.15),
        child: const Icon(Icons.chat_bubble_outline, color: AppTheme.brand2),
      ),
      title: Text(
        conversation.title,
        maxLines: 1,
        overflow: TextOverflow.ellipsis,
      ),
      subtitle: Text(
        conversation.lastMessage,
        maxLines: 1,
        overflow: TextOverflow.ellipsis,
        style: const TextStyle(color: AppTheme.muted),
      ),
      trailing: Text(
        timeAgo(conversation.updatedAt),
        style: const TextStyle(color: AppTheme.muted, fontSize: 12),
      ),
      selected: selected,
      selectedTileColor: AppTheme.brand.withValues(alpha: 0.12),
      onTap: onTap,
    );
  }
}
