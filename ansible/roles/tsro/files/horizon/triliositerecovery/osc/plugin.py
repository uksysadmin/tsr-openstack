"""OpenStack Client plugin for Trilio Site Recovery."""

import logging

from osc_lib import utils

LOG = logging.getLogger(__name__)

DEFAULT_PROTECTOR_API_VERSION = '1'
API_VERSION_OPTION = 'os_protector_api_version'
API_NAME = 'protector'
API_VERSIONS = {
    '1': 'triliositerecovery.v1.client.Client',
}


def make_client(instance):
    protector_client = utils.get_client_class(
        API_NAME,
        instance._api_version[API_NAME],
        API_VERSIONS
    )

    LOG.debug('Instantiating protector client: %s', protector_client)

    endpoint = instance.get_endpoint_for_service_type(
        API_NAME,
        region_name=instance._region_name,
        interface=instance._interface,
    )

    client = protector_client(
        session=instance.session,
        endpoint=endpoint,
        region_name=instance._region_name,
    )

    return client


def build_option_parser(parser):
    parser.add_argument(
        '--os-protector-api-version',
        metavar='<protector-api-version>',
        default=utils.env('OS_PROTECTOR_API_VERSION',
                          default=DEFAULT_PROTECTOR_API_VERSION),
        help='Protector API version, default=' +
             DEFAULT_PROTECTOR_API_VERSION +
             ' (Env: OS_PROTECTOR_API_VERSION)',
    )
    return parser
