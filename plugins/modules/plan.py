#!/usr/bin/python
DOCUMENTATION = r"""
module: plan
short_description: Resolve a host's settings into a validator launch plan
description: Implemented by the action plugin of the same name.
options:
  node: {description: Settings of the host., type: dict, required: true}
  client_paths: {description: Directories with client files., type: list, elements: path, required: true}
  builder_paths: {description: Directories with builder folders., type: list, elements: path, required: true}
author: Point Group Labs (@pointgroup-labs)
"""
