from rest_framework.pagination import PageNumberPagination


class StandardResultsPagination(PageNumberPagination):
    """
    page_size_query_param lets the frontend request a denser or lighter
    page depending on the view (a compact task board vs a thumbnail-heavy
    file browser); max_page_size caps it so a client can't just ask for
    everything and defeat the point of paginating in the first place.
    """

    page_size = 50
    page_size_query_param = "page_size"
    max_page_size = 200
