import 'package:flutter_test/flutter_test.dart';

import 'package:ai_chat_app/app.dart';

void main() {
  testWidgets('app launches and shows brand', (WidgetTester tester) async {
    await tester.pumpWidget(const AiChatApp());
    expect(find.text('智枢 Ai Chat'), findsWidgets);
  });
}
