FROM python:3.11-slim

WORKDIR /app
RUN pip install --no-cache-dir torch==2.6.0 --index-url https://download.pytorch.org/whl/cpu
RUN pip install --no-cache-dir gliner==0.2.30 fastapi uvicorn
RUN python -c "from huggingface_hub import snapshot_download; snapshot_download('urchade/gliner_multi_pii-v1', revision='1fcf13e85f4eef5394e1fcd406cf2ca9ea82351d', local_dir='/opt/models/pii'); snapshot_download('microsoft/mdeberta-v3-base', revision='a0484667b22365f84929a935b5e50a51f71f159d', local_dir='/opt/models/tokenizer', allow_patterns=['config.json','tokenizer_config.json','tokenizer.json','spm.model','special_tokens_map.json'])"
RUN python -c "import json; p='/opt/models/pii/gliner_config.json'; d=json.load(open(p)); d['model_name']='/opt/models/tokenizer'; open(p,'w').write(json.dumps(d))"
ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 OMP_NUM_THREADS=2
COPY app.py .
EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
