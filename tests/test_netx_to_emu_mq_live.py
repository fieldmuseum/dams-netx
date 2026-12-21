'''Publish to a real RabbitMQ (TEST settings in .env). Run with:  pytest -m live'''

import json
import pika
import pytest
from utils import rabbit_tools as ur

pytestmark = pytest.mark.live


def test_publish_to_rabbitmq(live_config):
    '''A message published to the TEST queue can be read back'''

    del live_config  # skips the test when there's no .env
    rmq_config = ur.get_live_or_test_rmq(env='TEST')
    message = {'key': 'value'}

    connection = pika.BlockingConnection(pika.ConnectionParameters(
        host=rmq_config['HOST'], port=rmq_config['PORT'],
        credentials=rmq_config['credentials']))
    channel = connection.channel()
    channel.queue_declare(queue=rmq_config['QUEUE'])

    try:
        ur.publish_to_rabbitmq(json.dumps(message), env='TEST')
        method_frame, _, body = channel.basic_get(queue=rmq_config['QUEUE'], auto_ack=True)
        assert method_frame is not None
        assert json.loads(body) == message
    finally:
        connection.close()
