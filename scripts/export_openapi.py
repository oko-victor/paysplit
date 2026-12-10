"""Export the OpenAPI spec and generate a Postman collection (dev utility)."""
import json

from app.main import app

spec = app.openapi()
with open('docs/openapi.json', 'w', encoding='utf-8') as f:
    json.dump(spec, f, indent=2)


def folderize(spec):
    folders = {}
    for path, methods in spec.get('paths', {}).items():
        for method, op in methods.items():
            if method not in {'get', 'post', 'patch', 'put', 'delete'}:
                continue
            tag = (op.get('tags') or ['other'])[0]
            folders.setdefault(tag, []).append({
                'name': op.get('summary') or f"{method.upper()} {path}",
                'request': {
                    'method': method.upper(),
                    'header': [],
                    'url': {
                        'raw': '{{baseUrl}}' + path,
                        'host': ['{{baseUrl}}'],
                        'path': [seg for seg in path.strip('/').split('/') if seg],
                    },
                    'description': op.get('description') or '',
                },
                'response': [],
            })
    return folders


collection = {
    'info': {
        'name': 'PaySplit API',
        'schema': 'https://schema.getpostman.com/json/collection/v2.1.0/collection.json',
        'description': (
            'Import this collection, set the baseUrl variable '
            '(e.g. http://127.0.0.1:8000), and send requests that need a user '
            'with a Bearer access token from your auth provider.'
        ),
    },
    'variable': [
        {'key': 'baseUrl', 'value': 'http://127.0.0.1:8000'},
        {'key': 'accessToken', 'value': ''},
    ],
    'item': [{'name': tag, 'item': items} for tag, items in folderize(spec).items()],
}
with open('docs/postman_collection.json', 'w', encoding='utf-8') as f:
    json.dump(collection, f, indent=2)
print('openapi paths:', len(spec['paths']))
