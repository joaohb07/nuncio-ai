import os

MONGO_URI = os.getenv("MONGO_URI", "mongodb://nuncio-mongo:27017")
MONGO_DB = os.getenv("MONGO_DB", "nuncio")
QDRANT_URL = os.getenv("QDRANT_URL", "http://nuncio-qdrant:6333")
QDRANT_COLLECTION = os.getenv("QDRANT_COLLECTION", "nuncio_corpus")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://nuncio-ollama:11434")
OLLAMA_CHAT_MODEL = os.getenv("OLLAMA_CHAT_MODEL", "qwen2.5:3b")
OLLAMA_EMBED_MODEL = os.getenv("OLLAMA_EMBED_MODEL", "nomic-embed-text")
JWT_SECRET = os.getenv("JWT_SECRET", "dev-secret")
CORPUS_DIR = os.getenv("CORPUS_DIR", "/data/corpus")
