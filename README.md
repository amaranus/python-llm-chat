# python-llm-chat

<p align="center"> 
  <img src="python-llm-chat-logo.png" alt="python llm chat app logo" width="48">
</p>

Çalışan bir **OpenAI uyumlu** LLM sunucusuna (llama.cpp, LM Studio, vLLM, Ollama vb.) terminalden bağlanan
küçük bir sohbet istemcisi. **Sadece Python standart kütüphanesi** kullanır; MCP (Model Context Protocol)
sunucularına bağlanıp modelin araç çağırmasını (tool calling) destekler.

## Özellikler

- Akışlı (streaming) yanıtlar — model yazar yazmaz ekrana gelir
- Düşünce/muhakeme (reasoning) çıktıları soluk renkte ayrı gösterilir
- `/image <dosya>` ile mesaja resim ekleme (vision modelleri için)
- `/think <seviye>` ile modelin ne kadar düşüneceğini ayarlama
- MCP sunucuları: `mcp.json` üzerinden stdio ve HTTP sunucuları, otomatik tool calling
- Türkçe/Arap harfli metinlerde doğru biçimlendirme (arabic-reshaper + python-bidi kuruluysa)
- Sunucu hata mesajlarını (HTTP 400 vb.) ayrıntısıyla gösterir, desteklenmeyen reasoning seviyesine otomatik geri döner

## Gereksinimler

- **Python 3.14+** (`requires-python = ">=3.14"`)
- Önceden çalışan bir OpenAI uyumlu sohbet sunucusu (varsayılan adres `http://127.0.0.1:8080`)
- İsteğe bağlı: `arabic-reshaper`, `python-bidi` (Arap yazı biçimlendirme için; yoksa sohbet yine çalışır)

## Kurulum

### uv ile (önerilen)

```bash
uv sync
uv run chat.py
```

### pip / venv ile

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# Linux / macOS
source .venv/bin/activate

pip install -e .          # ya da: pip install arabic-reshaper python-bidi
python chat.py
```

## Sunucuyu başlatma (llama.cpp örneği)

İstemci kendi başına bir model çalıştırmaz; önce bir sunucu gerekir:

```bash
llama-server -m models/model.gguf --port 8080 --jinja
```

Sunucu hazır olduğunda `http://127.0.0.1:8080/v1/models` adresi JSON döner.

## Kullanım

```
python chat.py [--host 127.0.0.1] [--port 8080] [--think LEVEL] [--no-think]
               [--max-tokens 4096] [--mcp CONFIG] [--api-key KEY]
```

| Seçenek | Varsayılan | Açıklama |
| --- | --- | --- |
| `--host` | `127.0.0.1` | Sunucu adresi |
| `--port` | `8080` | Sunucu portu |
| `--think LEVEL` | sunucu varsayılanı | Düşünme seviyesi: `none`, `low`, `medium`, `high`, `xhigh` … (sunucunun chat template'i destekledikleri) |
| `--no-think` | – | `--think none` ile aynı |
| `--max-tokens` | `4096` | Yanıt başına azami token |
| `--mcp CONFIG` | `mcp.json` | MCP yapılandırma dosyası (`--mcp` değersizse `mcp.json`, hiç verilmezse `./.mcp.json` ya da `~/.config/mcp/mcp.json` aranır) |
| `--api-key KEY` | `$OPENAI_API_KEY` | `Authorization: Bearer <key>` başlığı |

### Sohbet komutları

| Komut | Ne yapar |
| --- | --- |
| *(yazı yaz + Enter)* | Mesajı gönderir |
| `/image <yol>` | Bir resim ekler, sonraki mesaja gider |
| `/think <seviye>` | Düşünme seviyesini değiştirir; `/think default` sunucunun varsayılanına döner |
| `/reset` | Yeni sohbet başlatır (geçmişi siler) |
| `/mcp ...` | MCP sunucu yönetimi (aşağıda) |
| `/quit`, `/exit` | Çıkış |

### Örnek oturum

```
you> merhaba, kendini tanıt
model> Merhaba! …
[42 chunks in 3.1 s]

you> /think high
(thinking: high)

you> /image C:\pics\grafik.png
(picture attached: grafik.png - now type your question)

you> bu grafikte ne var?
model> …
```

## MCP (araç çağırma)

Yapılandırma dosyası varsayılan olarak `mcp.json`'dır (örneği: `mcp.example.json`).
`stdio` ve `http` tipi sunucular desteklenir:

```json
{
  "mcpServers": {
    "mock": {
      "type": "stdio",
      "command": ".venv\\Scripts\\python.exe",
      "args": ["scripts/mock_mcp_server.py"]
    },
    "ornek-http": {
      "type": "http",
      "url": "http://localhost:5577/mcp",
      "headers": { "x-api-key": "BURAYA-ANAHTAR" }
    }
  }
}
```

> **Not:** `mcp.json` API anahtarı içerebildiği için `.gitignore`'dadır; paylaşırken `mcp.example.json` kullanın.

Sohbet sırasında:

```
/mcp list                     # bağlı sunucular
/mcp status                   # sunucu başına araç sayısı
/mcp tools mock               # bir sunucunun araçları
/mcp connect mock             # bağlan
/mcp disconnect mock          # bağlantıyı kes
/mcp reload                   # mcp.json'u yeniden yükle
/mcp call mock add {"a": 2, "b": 3}
```

Bağlı sunucuların araçları modele `sunucu__araç` adıyla function calling için sunulur; model bir araç
çağırdığında istemci sonucu çalıştırıp modele geri gönderir ve yanıtı akıtmaya devam eder.

Kendi MCP sunucunuzu denemek için `scripts/mock_mcp_server.py` (stdio, `echo` ve `add` araçları) kullanılabilir:

```bash
python chat.py --mcp mcp.json
/mcp connect mock
/mcp call mock add {"a": 7, "b": 5}
```

## Düşünme (reasoning) seviyeleri hakkında

`--think` değeri sunucunun chat template'ine göredir; her sunucu aynı seviyeleri desteklemez.
Desteklenmeyen bir seviye verilirse istemci sunucunun mesajından desteklenen seviyeleri okur,
uygun birine düşer ve isteği otomatik tekrarlar:

```
(reasoning level 'medium' not accepted: HTTP 400 Bad Request: reasoning_effort "medium" is not
 supported by the chat template, supported levels: low, high, xhigh)
(this server supports: none, low, high, xhigh)
(retrying with thinking: low)
```

## Proje yapısı

```
chat.py       # sohbet istemcisi (CLI + akış + tool calling döngüsü)
mcp.py        # MCP istemcisi (JSON-RPC 2.0, stdio + HTTP)
mcp.example.json
scripts/mock_mcp_server.py   # test amaçlı minimal stdio MCP sunucusu
```

## Lisans

[MIT](LICENSE) © 2025 amaranus
