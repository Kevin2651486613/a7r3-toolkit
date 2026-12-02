"""Inspect sender firmware (od15 / pp16) and idle pin status without sending camera records."""
import argparse
import json
from pico_link import Link

ACCEPTED = (b'zve10_uart_od 15', b'zve10_uart_pp 16')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', required=True)
    args = parser.parse_args()
    link = Link(args.port)
    try:
        version = link.exchange(1)
        if version not in ACCEPTED:
            raise ValueError('Expected od15/pp16 sender, received ' + repr(version))
        status = link.status()
        if (status['mode'] != 0 or status['gpio_function'] != 5 or
                status['pull_up'] or status['pull_down'] or status['blob_pending']):
            raise ValueError('Sender is not idle with high-impedance TX')
        print(json.dumps({'firmware': version.decode(), 'status': status}, indent=2))
    finally:
        link.serial.close()


if __name__ == '__main__':
    main()
