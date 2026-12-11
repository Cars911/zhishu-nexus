import 'package:flutter/material.dart';

import '../models/conversation.dart';
import '../models/message.dart';
import '../theme/app_theme.dart';
import 'message_bubble.dart';

class ChatScreen extends StatefulWidget {
  final Conversation conversation;
  final ValueChanged<String> onSend;
  final VoidCallback? onBack;
  final bool isStreaming;

  const ChatScreen({
    super.key,
    required this.conversation,
    required this.onSend,
    this.onBack,
    this.isStreaming = false,
  });

  @override
  State<ChatScreen> createState() => _ChatScreenState();
}

class _ChatScreenState extends State<ChatScreen> {
  final TextEditingController _ctrl = TextEditingController();
  final ScrollController _scroll = ScrollController();

  @override
  void dispose() {
    _ctrl.dispose();
    _scroll.dispose();
    super.dispose();
  }

  void _submit() {
    final String t = _ctrl.text.trim();
    if (t.isEmpty || widget.isStreaming) return;
    widget.onSend(t);
    _ctrl.clear();
    _scrollToBottom();
  }

  void _scrollToBottom() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (_scroll.hasClients) {
        _scroll.jumpTo(_scroll.position.maxScrollExtent);
      }
    });
  }

  @override
  void didUpdateWidget(covariant ChatScreen oldWidget) {
    super.didUpdateWidget(oldWidget);
    _scrollToBottom();
  }

  @override
  Widget build(BuildContext context) {
    _scrollToBottom();
    final List<dynamic> messages = widget.conversation.messages;
    return Column(
      children: <Widget>[
        Container(
          padding: const EdgeInsets.all(12),
          decoration: const BoxDecoration(
            border: Border(bottom: BorderSide(color: Colors.white10)),
          ),
          child: Row(
            children: <Widget>[
              if (widget.onBack != null)
                IconButton(
                  icon: const Icon(Icons.arrow_back),
                  tooltip: '返回',
                  onPressed: widget.onBack,
                ),
              Expanded(
                child: Text(
                  widget.conversation.title,
                  style: Theme.of(context).textTheme.titleMedium,
                ),
              ),
            ],
          ),
        ),
        Expanded(
          child: ListView.builder(
            controller: _scroll,
            padding: const EdgeInsets.all(12),
            itemCount: messages.length + (widget.isStreaming ? 1 : 0),
            itemBuilder: (_, int i) {
              if (widget.isStreaming && i == messages.length) {
                return const Align(
                  alignment: Alignment.centerLeft,
                  child: Padding(
                    padding: EdgeInsets.symmetric(vertical: 4),
                    child: Text('正在思考…',
                        style: TextStyle(color: AppTheme.muted)),
                  ),
                );
              }
              return MessageBubble(message: messages[i] as Message);
            },
          ),
        ),
        SafeArea(
          child: Padding(
            padding: const EdgeInsets.all(10),
            child: Row(
              children: <Widget>[
                Expanded(
                  child: TextField(
                    controller: _ctrl,
                    enabled: !widget.isStreaming,
                    decoration: const InputDecoration(hintText: '输入消息…'),
                    onSubmitted: (_) => _submit(),
                  ),
                ),
                const SizedBox(width: 8),
                IconButton.filled(
                  onPressed: widget.isStreaming ? null : _submit,
                  icon: widget.isStreaming
                      ? const SizedBox(
                          height: 18,
                          width: 18,
                          child: CircularProgressIndicator(
                            strokeWidth: 2,
                            color: Color(0xFF06101F),
                          ),
                        )
                      : const Icon(Icons.send),
                ),
              ],
            ),
          ),
        ),
      ],
    );
  }
}
