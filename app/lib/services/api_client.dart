import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';

import '../config/app_config.dart';

/// 全局取 token 的回调（由 main() 注入，读取 flutter_secure_storage）。
typedef TokenProvider = Future<String?> Function();

/// 401 / 未登录统一回调（由 main() 注入：清 token + 跳登录 + Snackbar）。
typedef UnauthorizedCallback = Future<void> Function();

/// 后端 HTTP 客户端（Dio 实现）。
///
/// 负责：
/// - 统一注入 `Authorization: Bearer <token>`（请求拦截器）
/// - 捕获 401 并回调 [onUnauthorized]（错误拦截器）
/// - 暴露业务接口：会话历史、非流式 / 流式对话、SSO 令牌与设备码
class ApiClient {
  static final ApiClient _instance = ApiClient._internal();
  factory ApiClient() => _instance;

  late final Dio _dio;
  TokenProvider _getToken = () async => null;
  UnauthorizedCallback? _onUnauthorized;

  ApiClient._internal() {
    _dio = Dio(
      BaseOptions(
        baseUrl: AppConfig.apiBaseUrl,
        connectTimeout: const Duration(seconds: 15),
        receiveTimeout: const Duration(seconds: 60),
        headers: <String, String>{'Content-Type': 'application/json'},
      ),
    );
    _dio.interceptors.add(
      InterceptorsWrapper(
        onRequest: (RequestOptions options, RequestInterceptorHandler handler) async {
          final String? token = await _getToken();
          if (token != null && token.isNotEmpty) {
            options.headers['Authorization'] = 'Bearer $token';
          }
          handler.next(options);
        },
        onError: (DioException error, ErrorInterceptorHandler handler) async {
          if (error.response?.statusCode == 401) {
            await _onUnauthorized?.call();
          }
          handler.next(error);
        },
      ),
    );
  }

  /// 注入 token 提供者与 401 处理回调（应在 runApp 前调用一次）。
  void configure({
    required TokenProvider getToken,
    UnauthorizedCallback? onUnauthorized,
  }) {
    _getToken = getToken;
    _onUnauthorized = onUnauthorized;
  }

  // ---------------- 业务接口 ----------------

  /// GET /v1/data/conversations?user_id=<用户名>&limit=50
  /// 返回 conversations 列表（扁平消息行，见后端 schemas）。
  Future<List<dynamic>> getConversations(String userId, {int limit = 50}) async {
    final Response<Map<String, dynamic>> resp = await _dio.get<Map<String, dynamic>>(
      '/v1/data/conversations',
      queryParameters: <String, dynamic>{'user_id': userId, 'limit': limit},
    );
    final Map<String, dynamic>? data = resp.data;
    if (data == null) throw Exception('空响应');
    final dynamic convs = data['conversations'];
    if (convs is List<dynamic>) return convs;
    throw Exception('返回格式异常');
  }

  /// POST /v1/chat（非流式 JSON）。
  Future<Map<String, dynamic>> postChat(Map<String, dynamic> body) async {
    final Response<Map<String, dynamic>> resp =
        await _dio.post<Map<String, dynamic>>('/v1/chat', data: body);
    return resp.data!;
  }

  /// POST /v1/chat/stream（SSE 流式）。
  /// 返回按事件分发的 Stream，每个事件为解析后的 JSON Map（含 type 字段）。
  Stream<Map<String, dynamic>> postChatStream(Map<String, dynamic> body) async* {
    late Response<ResponseBody> resp;
    try {
      resp = await _dio.post<ResponseBody>(
        '/v1/chat/stream',
        data: body,
        options: Options(
          responseType: ResponseType.stream,
          headers: <String, String>{'Accept': 'text/event-stream'},
        ),
      );
    } on DioException catch (e) {
      throw Exception(_dioErrorToMessage(e));
    }
    final Stream<Uint8List>? stream = resp.data?.stream;
    if (stream == null) throw Exception('空流式响应');
    await for (final Map<String, dynamic> event in _parseSse(stream)) {
      yield event;
    }
  }

  // ---------------- SSO 接口 ----------------

  /// POST /v1/sso/token —— PKCE 换取 token。
  Future<Map<String, dynamic>> postSsoToken(Map<String, dynamic> body) async {
    final Response<Map<String, dynamic>> resp =
        await _dio.post<Map<String, dynamic>>('/v1/sso/token', data: body);
    return resp.data!;
  }

  /// POST /v1/sso/device/start —— 设备码启动。
  Future<Map<String, dynamic>> postDeviceStart(Map<String, dynamic> body) async {
    final Response<Map<String, dynamic>> resp =
        await _dio.post<Map<String, dynamic>>('/v1/sso/device/start', data: body);
    return resp.data!;
  }

  /// POST /v1/sso/device/token —— 设备码轮询。
  Future<Map<String, dynamic>> postDeviceToken(Map<String, dynamic> body) async {
    final Response<Map<String, dynamic>> resp =
        await _dio.post<Map<String, dynamic>>('/v1/sso/device/token', data: body);
    return resp.data!;
  }

  // ---------------- SSE 解析 ----------------

  /// 将 SSE 字节流按 `\n\n` 切分，取出以 `data: ` 开头的行并 jsonDecode。
  Stream<Map<String, dynamic>> _parseSse(Stream<Uint8List> bytes) async* {
    String buffer = '';
    await for (final Uint8List chunk in bytes) {
      buffer += utf8.decode(chunk);
      int idx;
      while ((idx = buffer.indexOf('\n\n')) != -1) {
        final String raw = buffer.substring(0, idx);
        buffer = buffer.substring(idx + 2);
        final Map<String, dynamic>? event = _parseEvent(raw);
        if (event != null) yield event;
      }
    }
    if (buffer.trim().isNotEmpty) {
      final Map<String, dynamic>? event = _parseEvent(buffer);
      if (event != null) yield event;
    }
  }

  Map<String, dynamic>? _parseEvent(String block) {
    for (final String line in block.split('\n')) {
      final String trimmed = line.trim();
      if (trimmed.startsWith('data: ')) {
        final String jsonStr = trimmed.substring(6);
        try {
          final dynamic decoded = jsonDecode(jsonStr);
          if (decoded is Map<String, dynamic>) return decoded;
        } catch (_) {
          // 忽略无法解析的数据块
        }
      }
    }
    return null;
  }

  /// 把 DioException 转为用户可读信息（含后端 401 detail）。
  String _dioErrorToMessage(DioException e) {
    if (e.response != null) {
      final dynamic detail = e.response!.data;
      if (detail is Map<String, dynamic> && detail['detail'] != null) {
        return detail['detail'].toString();
      }
      return '请求失败（${e.response!.statusCode}）';
    }
    if (e.type == DioExceptionType.connectionTimeout ||
        e.type == DioExceptionType.receiveTimeout ||
        e.type == DioExceptionType.connectionError) {
      return '连接失败，请确认后端是否已启动';
    }
    return '网络异常，请检查网络连接';
  }
}
