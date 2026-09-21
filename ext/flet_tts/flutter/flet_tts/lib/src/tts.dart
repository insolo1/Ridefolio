import 'package:flet/flet.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_tts/flutter_tts.dart';

class TtsService extends FletService {
  TtsService({required super.control});

  final FlutterTts _tts = FlutterTts();
  bool _ready = false;

  @override
  void init() {
    super.init();
    debugPrint("Tts(${control.id}).init");
    control.addInvokeMethodListener(_invokeMethod);
    _configure();
  }

  @override
  void update() {
    debugPrint("Tts(${control.id}).update: ${control.properties}");
  }

  Future<void> _configure() async {
    try {
      await _tts.setLanguage("ru-RU");
      await _tts.setSpeechRate(0.5);
      await _tts.setPitch(1.0);
      await _tts.setVolume(1.0);
      _ready = true;
      debugPrint("Tts configured");
    } catch (e) {
      debugPrint("Tts configure failed: $e");
    }
  }

  Future<dynamic> _invokeMethod(String name, dynamic args) async {
    debugPrint("Tts.$name($args)");
    switch (name) {
      case "speak":
        final text = (args is Map) ? args["text"] : null;
        if (text == null || text is! String || text.isEmpty) {
          return false;
        }
        if (!_ready) {
          await _configure();
        }
        final res = await _tts.speak(text);
        return res == 1;
      default:
        throw Exception("Unknown Tts method: $name");
    }
  }

  @override
  void dispose() {
    debugPrint("Tts(${control.id}).dispose()");
    control.removeInvokeMethodListener(_invokeMethod);
    _tts.stop();
    super.dispose();
  }
}
