import hashlib,json
from app.core.config import settings


def model_fingerprint(config,connection):
    provider=connection or {'model':config.get('model',settings.deepseek_model),
                           'base_url':settings.deepseek_base_url,'protocol':'openai'}
    return hashlib.sha256(json.dumps({key:provider.get(key,'openai' if key=='protocol' else None)
        for key in ('model','base_url','protocol')},sort_keys=True).encode()).hexdigest()
