# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded, read-only scene queries. Call only on Blender's main thread."""
import json
import bpy


def scene_snapshot(context=None):
    context = context or bpy.context
    objects = list(context.scene.objects)
    return {'blender': bpy.app.version_string, 'mode': context.mode,
            'active': context.active_object.name if context.active_object else None,
            'object_count': len(objects), 'objects_truncated': len(objects) > 200,
            'objects': [{'name': obj.name, 'type': obj.type,
                         'location': list(obj.location), 'selected': obj.select_get()}
                        for obj in objects[:200]]}


def object_info(obj):
    return {'name': obj.name, 'type': obj.type, 'location': list(obj.location),
            'dimensions': list(obj.dimensions), 'matrix_world': [list(row) for row in obj.matrix_world],
            'parent': obj.parent.name if obj.parent else None,
            'materials': [slot.material.name if slot.material else None for slot in obj.material_slots],
            'modifiers': [{'name': mod.name, 'type': mod.type} for mod in list(obj.modifiers)[:100]]}


def mesh_info(obj, offset, limit):
    if obj.type != 'MESH':
        raise ValueError('Requested object is not a mesh')
    if obj.mode == 'EDIT':
        raise ValueError('Mesh is in Edit Mode; finish editing before querying mesh data')
    mesh = obj.data
    end = offset + limit
    return {'object': obj.name, 'space': 'object-local, original mesh before modifiers',
            'offset': offset, 'limit': limit,
            'counts': {'vertices': len(mesh.vertices), 'polygons': len(mesh.polygons),
                       'loops': len(mesh.loops), 'uv_layers': len(mesh.uv_layers)},
            'vertices': [{'index': v.index, 'co': list(v.co)} for v in mesh.vertices[offset:end]],
            'polygons': [{'index': face.index, 'vertices': list(face.vertices),
                          'material_index': face.material_index,
                          'loop_start': face.loop_start, 'loop_total': face.loop_total}
                         for face in mesh.polygons[offset:end]],
            'loops': [{'index': loop.index, 'vertex_index': loop.vertex_index}
                      for loop in mesh.loops[offset:end]],
            'uv_layers': [{'name': layer.name,
                           'uv': [list(item.uv) for item in layer.data[offset:end]]}
                          for layer in list(mesh.uv_layers)[:8]],
            'paging': 'Each array is independently sliced by offset/limit; request further pages using counts.'}


def material_info(material):
    nodes = material.node_tree.nodes if material.use_nodes and material.node_tree else []
    return {'name': material.name, 'diffuse_color': list(material.diffuse_color),
            'nodes': [{'name': node.name, 'type': node.bl_idname,
                       'image': node.image.name if node.type == 'TEX_IMAGE' and node.image else None,
                       'inputs': {socket.name: (list(socket.default_value)
                                               if not isinstance(socket.default_value, (str, bool, int, float))
                                               else socket.default_value)
                                  for socket in node.inputs if hasattr(socket, 'default_value')
                                  and socket.type in {'VALUE', 'INT', 'BOOLEAN', 'STRING', 'VECTOR', 'RGBA'}}}
                      for node in list(nodes)[:100]],
            'links': ([{'from': link.from_node.name, 'output': link.from_socket.name,
                        'to': link.to_node.name, 'input': link.to_socket.name}
                       for link in list(material.node_tree.links)[:300]]
                      if material.use_nodes and material.node_tree else [])}


def query_scene(requests):
    """Fixed query kinds, paging and total payload cap; never run model-provided code."""
    results = []
    size = 0
    for request in requests[:10]:
        try:
            kind = request['kind']
            offset = max(0, int(request.get('offset', 0)))
            limit = max(1, min(2000, int(request.get('limit', 200))))
            name = request.get('object', '')
            obj = bpy.context.scene.objects.get(name)
            if kind == 'scene':
                objects = list(bpy.context.scene.objects)
                data = {'object_count': len(objects), 'offset': offset,
                        'objects': [object_info(o) for o in objects[offset:offset + min(limit, 200)]]}
            elif kind in {'object', 'mesh'}:
                if not obj:
                    raise ValueError('Object not found in current scene: ' + name)
                data = object_info(obj) if kind == 'object' else mesh_info(obj, offset, limit)
            elif kind == 'materials':
                materials = ([slot.material for slot in obj.material_slots if slot.material]
                             if obj else list(bpy.data.materials) if not name else None)
                if materials is None:
                    raise ValueError('Object not found: ' + name)
                data = {'count': len(materials), 'offset': offset,
                        'materials': [material_info(m) for m in materials[offset:offset + min(limit, 20)]]}
            elif kind == 'images':
                images = list(bpy.data.images)
                data = {'count': len(images), 'offset': offset,
                        'images': [{'name': image.name, 'size': list(image.size),
                                    'source': image.source, 'filepath': image.filepath,
                                    'packed': bool(image.packed_file)}
                                   for image in images[offset:offset + min(limit, 200)]]}
            else:
                raise ValueError('Unknown scene query kind')
            item = {'request': request, 'data': data}
            size += len(json.dumps(item))
            if size > 1_000_000:
                results.append({'error': 'Scene info payload limit reached; request fewer items or smaller pages.'})
                break
            results.append(item)
        except Exception as exc:
            results.append({'request': request, 'error': str(exc)})
    if len(requests) > 10:
        results.append({'error': 'At most 10 queries per round; remaining queries were skipped.'})
    return results
