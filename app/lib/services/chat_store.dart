import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';

import '../models/conversation.dart';
import '../models/message.dart';
import 'api_client.dart';
import 'chat_repository.dart';

/// 数据加载状态。
enum LoadState { loading, success, error }

/// 轻量状态持有（不引入额外状态库）：数据变化时回调 [onChanged] / [onError]。
class ChatStore {
  final ChatRepository _repo = ChatRepository();
  final ApiClient _api = ApiClient();

  List<Conversation> conversations = const [];
  LoadState state = LoadState.loading;
  String? errorMessage;
  bool isStreaming = false;

  VoidCallback? onChanged;
  void Function(String)? onError;
  void Function(String)? onLoadError;

  Future<void> load() async {
    state = LoadState.loading;
    errorMessage = null;
    onChanged?.call();
    try {
      conversations = await _repo.load();
      state = LoadState.success;
    } catch (e) {
      state = LoadState.error;
      errorMessage = _messageOf(e);
      onLoadError?.call(errorMessage!);
    }
    onChanged?.call();
  }

  /// 发送消息（流式）：追加用户消息 → 建空助手消息 → 增量追加 token。
  Future<void> send(String conversationId, String text) async {
    if (isStreaming) return;
    final Conversation? conv = _find(conversationId);
    if (conv == null) return;

    isStreaming = true;
    errorMessage = null;

    final DateTime now = DateTime.now();
    conv.messages.add(
      Message(
        id: 'u_${now.microsecondsSinceEpoch}',
        text: text,
        isUser: true,
        sentAt: now,
      ),
    );
    conv.lastMessage = text;
    conv.updatedAt = now;

    final int assistantIndex = conv.messages.length;
    conv.messages.add(
      Message(
        id: 'a_${now.microsecondsSinceEpoch}',
        text: '',
        isUser: false,
        sentAt: now,
      ),
    );
    onChanged?.call();

    try {
      final Map<String, dynamic> body = <String, dynamic>{
        'message': text,
        'user_id': ChatRepository.defaultUserId,
        'mode': 'role',
        'model': 'auto',
        'deep_thinking': false,
        'web_search': false,
      };

      await for (final Map<String, dynamic> event in _api.postChatStream(body)) {
        final String type = (event['type'] ?? '').toString();
        if (type == 'answer') {
          final String content = (event['content'] ?? '').toString();
          final Message current = conv.messages[assistantIndex];
          conv.messages[assistantIndex] =
              current.copyWith(text: current.text + content);
          onChanged?.call();
        } else if (type == 'error') {
          throw Exception((event['message'] ?? '生成失败').toString());
        }
        // thinking_* / web_results / done 暂忽略
      }
      state = LoadState.success;
    } catch (e) {
      state = LoadState.error;
      errorMessage = _messageOf(e);
      onError?.call(errorMessage!);
    } finally {
      isStreaming = false;
      onChanged?.call();
    }
  }

  Conversation? _find(String id) {
    for (final Conversation c in conversations) {
      if (c.id == id) return c;
    }
    return null;
  }

  String _messageOf(Object e) {
    if (e is DioException) return '网络异常，请检查后端是否已启动';
    return e.toString().replaceFirst('Exception: ', '');
  }
}
