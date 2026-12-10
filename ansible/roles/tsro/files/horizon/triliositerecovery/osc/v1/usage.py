"""Usage / Billing report commands"""

import sys

from osc_lib.command import command
from triliositerecovery.osc.v1 import args


class UsageSummary(command.Lister):
    """Show current usage summary per tenant (admin only)"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super().get_parser(prog_name))
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        columns = (
            'Tenant',
            'Protected VMs',
            'Protection Groups',
            'Volume Capacity (GB)',
        )

        summary = client.usage.summary()
        tenants = summary.get('tenants', [])

        rows = (
            (
                t.get('tenant_name', t.get('tenant_id', '')),
                t.get('protected_vm_count', 0),
                t.get('protection_group_count', 0),
                t.get('total_capacity_gb', 0),
            )
            for t in tenants
        )

        return (columns, rows)


class UsageReport(command.Command):
    """Generate usage report (admin only)"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super().get_parser(prog_name))
        parser.add_argument(
            '--period',
            metavar='<period>',
            default='monthly',
            choices=['monthly', 'quarterly', 'annual'],
            help='Report period: monthly (default), quarterly, annual',
        )
        parser.add_argument(
            '--start-date',
            metavar='<YYYY-MM-DD>',
            help='Explicit start date (overrides --period)',
        )
        parser.add_argument(
            '--end-date',
            metavar='<YYYY-MM-DD>',
            help='Explicit end date (overrides --period)',
        )
        parser.add_argument(
            '--format',
            dest='report_format',
            metavar='<format>',
            default='pdf',
            choices=['pdf', 'json'],
            help='Output format: pdf (default), json',
        )
        parser.add_argument(
            '--output',
            metavar='<file>',
            help='Output file path (default: auto-named for PDF, stdout for JSON)',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        fmt = parsed_args.report_format

        result = client.usage.report(
            period=parsed_args.period,
            start_date=parsed_args.start_date,
            end_date=parsed_args.end_date,
            fmt=fmt,
        )

        if fmt == 'pdf':
            if parsed_args.output:
                output_path = parsed_args.output
            else:
                output_path = f"trilio-usage-report-{parsed_args.period}.pdf"

            with open(output_path, 'wb') as f:
                f.write(result)
            print(f"Report saved to {output_path}")

        elif fmt == 'json':
            import json
            output = json.dumps(result, indent=2)
            if parsed_args.output:
                with open(parsed_args.output, 'w') as f:
                    f.write(output)
                print(f"Report saved to {parsed_args.output}")
            else:
                print(output)
