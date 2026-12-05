# インストール

## 要件

- Python 3.11 以降
- 動画ダウンロードを利用する場合は、TLS ホスト名検証に対応した FFmpeg 8.0 以降、または GnuTLS・libtls・Schannel・SecureTransport のいずれかを使うビルド

## パッケージのインストール

```bash
pip install niconico.py
```

## FFmpeg

動画ダウンロードでは、TLS ホスト名検証に対応した FFmpeg 8.0 以降、または GnuTLS・libtls・Schannel・SecureTransport のいずれかを使うビルドを利用します。OpenSSL を使う FFmpeg 4〜7 はホスト名検証に対応せず、mbedTLS ビルドは明示的な CA ファイルなしでは必要な信頼検証を確立できないため、安全なダウンロードには使用できません。
`ffmpeg` コマンドを PATH から実行できる状態にしてください。

```bash
ffmpeg -version
```
