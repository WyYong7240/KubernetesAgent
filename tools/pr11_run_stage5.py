"""Run the isolated controlled-incident acceptance and wait through final cleanup."""
import argparse
import getpass
import sys
from pr11_live_operator import Operator
from pr11_run_stage4 import run_case


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--user',required=True)
    parser.add_argument('--password-stdin',action='store_true')
    args=parser.parse_args()
    password=sys.stdin.readline().strip() if args.password_stdin else getpass.getpass('SSH password: ')
    op=Operator(args.user,password)
    try:
        image=op.get('deployment','pr10-executor')['spec']['template']['spec']['containers'][0]['image']
        return run_case(op,'controlled_incident',args.user,password,image,stage5=True)
    finally:op.close()


if __name__=='__main__':raise SystemExit(main())
