'''
Send a message to the remote RabbitMQ (RABBITMQ_* in .env). Run with:  pytest -m live
https://www.rabbitmq.com/tutorials/tutorial-one-python
'''

import pika
import pytest

pytestmark = pytest.mark.live


def test_rabbitmq_remote_accepts_a_message(live_config):
    '''Connect, declare a test queue and publish to it'''

    credentials = pika.PlainCredentials(
        username=live_config['RABBITMQ_USER_ID'],
        password=live_config['RABBITMQ_USER_PW']
        )
    connection = pika.BlockingConnection(pika.ConnectionParameters(
        host=live_config['RABBITMQ_HOST'],
        port=live_config['RABBITMQ_PORT'],
        credentials=credentials
        ))

    try:
        channel = connection.channel()
        channel.queue_declare(queue='rabbit-test')
        channel.basic_publish(exchange='', routing_key='rabbit-test', body='Test rabbit')
    finally:
        connection.close()
